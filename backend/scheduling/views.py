from datetime import time

from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from academics.models import Hall
from academics.serializers import HallSerializer
from academics.views import TenantScopedModelViewSet
from accounts.permissions import IsAdminOrHOD, IsAuthenticatedAnyRole
from scheduling.clash_detection import detect_clashes
from scheduling.models import ScheduleEntry, Timetable
from scheduling.serializers import (
    ClashCheckRequestSerializer,
    ScheduleEntrySerializer,
    TimetableDetailSerializer,
    TimetableSerializer,
)


class TimetableViewSet(TenantScopedModelViewSet):
    """
    Timetable container API:
      - Admin / HOD: view & manage DRAFT, PUBLISHED, and ARCHIVED timetables, plus `publish` action.
      - Students / Lecturers: read-only access to PUBLISHED timetables in their tenant.
    """

    queryset = (
        Timetable.objects
        .select_related("batch", "degree_program")
        .prefetch_related(
            "entries__module",
            "entries__lecturer",
            "entries__hall",
            "entries__student_groups",
        )
        .order_by("-valid_from", "batch__name", "degree_program__code", "-version")
    )
    serializer_class = TimetableSerializer
    write_permission_classes = [IsAdminOrHOD]

    def get_serializer_class(self):
        if self.action == "retrieve":
            return TimetableDetailSerializer
        return TimetableSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        # Students and Lecturers only see PUBLISHED timetables
        if user.role not in ("ADMIN", "HOD"):
            qs = qs.filter(status=Timetable.Status.PUBLISHED)
        else:
            status_param = self.request.query_params.get("status")
            if status_param:
                qs = qs.filter(status=status_param.upper())

        batch = self.request.query_params.get("batch")
        degree = self.request.query_params.get("degree")
        if batch:
            qs = qs.filter(batch__name__iexact=batch)
        if degree:
            qs = qs.filter(degree_program__code__iexact=degree)
        return qs

    @action(detail=True, methods=["post"], permission_classes=[IsAdminOrHOD])
    def publish(self, request, pk=None):
        """
        Publish a DRAFT timetable:
          - Archives any currently PUBLISHED timetable for the same (batch, degree_program)
          - Sets status=PUBLISHED so Timetable.save() auto-assigns the next version (V1, V2, ...)
        """
        timetable = self.get_object()
        if timetable.status == Timetable.Status.PUBLISHED:
            return Response(
                {"detail": f"Timetable is already published as V{timetable.version}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            Timetable.objects.filter(
                tenant=timetable.tenant,
                batch=timetable.batch,
                degree_program=timetable.degree_program,
                status=Timetable.Status.PUBLISHED,
            ).exclude(pk=timetable.pk).update(status=Timetable.Status.ARCHIVED)

            timetable.status = Timetable.Status.PUBLISHED
            timetable.save()

        serializer = TimetableDetailSerializer(timetable, context={"request": request})
        return Response(serializer.data, status=status.HTTP_200_OK)


class ScheduleEntryViewSet(TenantScopedModelViewSet):
    """
    Individual class/lab slot API with real-time clash detection on create & update.
    """

    queryset = (
        ScheduleEntry.objects
        .select_related(
            "timetable",
            "timetable__batch",
            "timetable__degree_program",
            "module",
            "lecturer",
            "hall",
        )
        .prefetch_related("student_groups")
        .order_by("day_of_week", "start_time")
    )
    serializer_class = ScheduleEntrySerializer
    write_permission_classes = [IsAdminOrHOD]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        if user.role not in ("ADMIN", "HOD"):
            qs = qs.filter(timetable__status=Timetable.Status.PUBLISHED)

        timetable_id = self.request.query_params.get("timetable")
        batch = self.request.query_params.get("batch")
        degree = self.request.query_params.get("degree")
        day_of_week = self.request.query_params.get("day_of_week")
        lecturer_id = self.request.query_params.get("lecturer")
        hall_code = self.request.query_params.get("hall")

        if timetable_id and timetable_id.isdigit():
            qs = qs.filter(timetable_id=int(timetable_id))
        if batch:
            qs = qs.filter(timetable__batch__name__iexact=batch)
        if degree:
            qs = qs.filter(timetable__degree_program__code__iexact=degree)
        if day_of_week:
            qs = qs.filter(day_of_week=day_of_week.upper())
        if lecturer_id and lecturer_id.isdigit():
            qs = qs.filter(lecturer_id=int(lecturer_id))
        if hall_code:
            qs = qs.filter(hall__code__iexact=hall_code)
        return qs


class ClashCheckView(GenericAPIView):
    """
    Dry-run clash detection endpoint (POST /api/scheduling/check-clashes/).
    Returns {"has_clashes": bool, "clashes": [...]} without writing to the database.
    """

    permission_classes = [IsAdminOrHOD]
    serializer_class = ClashCheckRequestSerializer

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        clashes = detect_clashes(
            tenant=request.user.tenant,
            timetable=data["timetable"],
            day_of_week=data["day_of_week"],
            start_time=data["start_time"],
            end_time=data["end_time"],
            is_online=data.get("is_online", False),
            hall=data.get("hall"),
            lecturer=data.get("lecturer"),
            module=data.get("module"),
            student_groups=data.get("student_groups", []),
            exclude_entry_id=data.get("exclude_entry_id"),
        )
        return Response({"has_clashes": bool(clashes), "clashes": clashes})


class FreeHallsView(GenericAPIView):
    """
    Lists halls/labs in the user's tenant that have NO booked PUBLISHED sessions
    overlapping the requested (day, start_time, end_time).

    Query params:
      - day (required): e.g. MONDAY
      - start_time (required): HH:MM (e.g. 10:30)
      - end_time (required): HH:MM (e.g. 12:30)
      - hall_type (optional): LECTURE_HALL | COMPUTER_LAB | HARDWARE_LAB
      - min_capacity (optional): minimum usable_capacity integer
    """

    permission_classes = [IsAuthenticatedAnyRole]
    serializer_class = HallSerializer

    def get(self, request):
        tenant = getattr(request.user, "tenant", None)
        if tenant is None:
            return Response([])

        day = (request.query_params.get("day") or "").upper()
        start_str = request.query_params.get("start_time")
        end_str = request.query_params.get("end_time")

        valid_days = set(ScheduleEntry.DayOfWeek.values)
        if day not in valid_days:
            raise ValidationError({"day": f"Valid day is required: {sorted(valid_days)}"})
        if not start_str or not end_str:
            raise ValidationError({"time": "Both start_time and end_time (HH:MM) are required."})

        try:
            start_time = time.fromisoformat(start_str)
            end_time = time.fromisoformat(end_str)
        except ValueError:
            raise ValidationError({"time": "Invalid time format. Use HH:MM (24-hour)."})

        if start_time >= end_time:
            raise ValidationError({"end_time": "end_time must be after start_time."})

        booked_hall_ids = (
            ScheduleEntry.objects
            .filter(
                tenant=tenant,
                timetable__status=Timetable.Status.PUBLISHED,
                day_of_week=day,
                is_online=False,
                hall__isnull=False,
                start_time__lt=end_time,
                end_time__gt=start_time,
            )
            .values_list("hall_id", flat=True)
            .distinct()
        )

        halls = Hall.objects.filter(tenant=tenant).exclude(id__in=booked_hall_ids).order_by("code")

        hall_type = request.query_params.get("hall_type")
        min_capacity = request.query_params.get("min_capacity")
        if hall_type:
            halls = halls.filter(hall_type=hall_type)
        if min_capacity and min_capacity.isdigit():
            halls = halls.filter(usable_capacity__gte=int(min_capacity))

        serializer = self.get_serializer(halls, many=True)
        return Response(serializer.data)
