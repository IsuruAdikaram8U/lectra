from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from google import genai
from google.genai import types
from rest_framework import status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsAdmin, IsAdminOrHOD, IsAuthenticatedAnyRole

from .models import (
    Batch,
    DegreeProgram,
    Department,
    Hall,
    Lecturer,
    LecturerAvailability,
    Module,
    Notice,
    StudentGroup,
)
from .serializers import (
    BatchSerializer,
    DegreeProgramSerializer,
    DepartmentSerializer,
    HallSerializer,
    LecturerAvailabilitySerializer,
    LecturerSerializer,
    ModuleSerializer,
    NoticeSerializer,
    StudentGroupSerializer,
)


class TenantScopedModelViewSet(viewsets.ModelViewSet):
    """
    Base ViewSet enforcing multi-tenant isolation and role-based write access:
      - Read (GET): any authenticated user within the same tenant.
      - Write (POST/PUT/PATCH/DELETE): restricted by `write_permission_classes`.
    """

    write_permission_classes = [IsAdmin]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticatedAnyRole()]
        return [perm() for perm in self.write_permission_classes]

    def get_queryset(self):
        tenant = getattr(self.request.user, "tenant", None)
        if tenant is None:
            return self.queryset.none()
        return self.queryset.filter(tenant=tenant)

    def perform_create(self, serializer):
        tenant = getattr(self.request.user, "tenant", None)
        if tenant is None:
            raise ValidationError("Your account is not assigned to a faculty/tenant.")
        serializer.save(tenant=tenant)


class DepartmentViewSet(TenantScopedModelViewSet):
    queryset = Department.objects.all().order_by("code")
    serializer_class = DepartmentSerializer
    write_permission_classes = [IsAdmin]


class DegreeProgramViewSet(TenantScopedModelViewSet):
    queryset = DegreeProgram.objects.select_related("department").order_by("code")
    serializer_class = DegreeProgramSerializer
    write_permission_classes = [IsAdmin]


class BatchViewSet(TenantScopedModelViewSet):
    queryset = Batch.objects.prefetch_related("degree_enrollments__degree_program").order_by("name")
    serializer_class = BatchSerializer
    write_permission_classes = [IsAdmin]


class HallViewSet(TenantScopedModelViewSet):
    queryset = Hall.objects.all().order_by("code")
    serializer_class = HallSerializer
    write_permission_classes = [IsAdmin]

    def get_queryset(self):
        qs = super().get_queryset()
        hall_type = self.request.query_params.get("hall_type")
        min_capacity = self.request.query_params.get("min_capacity")
        if hall_type:
            qs = qs.filter(hall_type=hall_type)
        if min_capacity and min_capacity.isdigit():
            qs = qs.filter(usable_capacity__gte=int(min_capacity))
        return qs


class ModuleViewSet(TenantScopedModelViewSet):
    queryset = (
        Module.objects
        .select_related("department")
        .prefetch_related("degree_mappings__degree_program", "module_lecturers__lecturer")
        .order_by("semester", "code")
    )
    serializer_class = ModuleSerializer
    write_permission_classes = [IsAdminOrHOD]

    def get_queryset(self):
        qs = super().get_queryset()
        department = self.request.query_params.get("department")
        semester = self.request.query_params.get("semester")
        degree = self.request.query_params.get("degree")
        is_practical = self.request.query_params.get("is_practical")

        if department:
            qs = qs.filter(department__code__iexact=department)
        if semester and semester.isdigit():
            qs = qs.filter(semester=int(semester))
        if degree:
            qs = qs.filter(degree_mappings__degree_program__code__iexact=degree).distinct()
        if is_practical in ("true", "false"):
            qs = qs.filter(is_practical=(is_practical == "true"))
        return qs


class LecturerViewSet(TenantScopedModelViewSet):
    queryset = Lecturer.objects.select_related("department", "user").order_by("name")
    serializer_class = LecturerSerializer
    write_permission_classes = [IsAdminOrHOD]

    def get_queryset(self):
        qs = super().get_queryset()
        department = self.request.query_params.get("department")
        if department:
            qs = qs.filter(department__code__iexact=department)
        return qs


class LecturerAvailabilityViewSet(viewsets.ModelViewSet):
    """
    Scoped via `lecturer__tenant` since LecturerAvailability has no direct tenant FK.
    - Read: any authenticated user in the tenant.
    - Write: ADMIN/HOD for any lecturer in their tenant, OR a LECTURER for their own profile only.
    """

    queryset = LecturerAvailability.objects.select_related("lecturer", "lecturer__department").order_by(
        "lecturer__name", "day_of_week", "start_time"
    )
    serializer_class = LecturerAvailabilitySerializer
    permission_classes = [IsAuthenticatedAnyRole]

    def get_queryset(self):
        tenant = getattr(self.request.user, "tenant", None)
        if tenant is None:
            return self.queryset.none()

        qs = self.queryset.filter(lecturer__tenant=tenant)
        lecturer_id = self.request.query_params.get("lecturer")
        day_of_week = self.request.query_params.get("day_of_week")
        is_available = self.request.query_params.get("is_available")

        if lecturer_id and lecturer_id.isdigit():
            qs = qs.filter(lecturer_id=int(lecturer_id))
        if day_of_week:
            qs = qs.filter(day_of_week=day_of_week.upper())
        if is_available in ("true", "false"):
            qs = qs.filter(is_available=(is_available == "true"))
        return qs

    def _assert_can_modify(self, lecturer):
        user = self.request.user
        if user.role in ("ADMIN", "HOD"):
            return
        if user.role == "LECTURER" and lecturer.user_id == user.id:
            return
        raise PermissionDenied("You can only modify your own lecturer availability.")

    def perform_create(self, serializer):
        self._assert_can_modify(serializer.validated_data["lecturer"])
        serializer.save()

    def perform_update(self, serializer):
        self._assert_can_modify(serializer.instance.lecturer)
        if "lecturer" in serializer.validated_data:
            self._assert_can_modify(serializer.validated_data["lecturer"])
        serializer.save()

    def perform_destroy(self, instance):
        self._assert_can_modify(instance.lecturer)
        instance.delete()


class StudentGroupViewSet(TenantScopedModelViewSet):
    queryset = StudentGroup.objects.prefetch_related("batch_mappings__batch").order_by("name")
    serializer_class = StudentGroupSerializer
    write_permission_classes = [IsAdmin]


class NoticeViewSet(TenantScopedModelViewSet):
    """
    Notices & PDF Resources API:
      - Admin / HOD: create, upload PDF attachments, edit, and view all tenant notices.
      - Students / Lecturers: read-only access strictly filtered by active status,
        expiry, target_roles, and (for students with a profile) target_batches & target_degrees.
    """

    queryset = (
        Notice.objects
        .select_related("created_by")
        .prefetch_related("target_batches", "target_degrees")
        .order_by("-published_at")
    )
    serializer_class = NoticeSerializer
    write_permission_classes = [IsAdminOrHOD]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        now = timezone.now()

        if user.role in ("ADMIN", "HOD"):
            active_only = self.request.query_params.get("active_only")
            if active_only == "true":
                qs = qs.filter(is_active=True).filter(
                    Q(expires_at__isnull=True) | Q(expires_at__gt=now)
                )
            return qs

        # Students & Lecturers only see active, non-expired notices targeted to their role
        qs = (
            qs.filter(is_active=True)
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
            .filter(Q(target_roles=[]) | Q(target_roles__contains=[user.role]))
        )

        if user.role == "STUDENT":
            profile = getattr(user, "student_profile", None)
            if profile is not None:
                qs = qs.filter(
                    Q(target_batches__isnull=True) | Q(target_batches=profile.batch)
                ).filter(
                    Q(target_degrees__isnull=True) | Q(target_degrees=profile.degree_program)
                )
            else:
                # Students without a profile only see broadcast notices (no batch/degree restriction)
                qs = qs.filter(target_batches__isnull=True, target_degrees__isnull=True)

        return qs.distinct()

    def perform_create(self, serializer):
        tenant = getattr(self.request.user, "tenant", None)
        if tenant is None:
            raise ValidationError("Your account is not assigned to a faculty/tenant.")
        serializer.save(tenant=tenant, created_by=self.request.user)


class AssistantChatView(APIView):
    # Requires login (any role) — an AI endpoint with zero auth is an open
    # invitation for anyone on the internet to burn through your Gemini
    # API quota/billing for free, with nothing to stop them.
    permission_classes = [IsAuthenticatedAnyRole]

    def post(self, request):
        message = request.data.get('message', '').strip()
        if not message:
            return Response(
                {"error": "message is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # RAG step 1: pull REAL data from our own database first, scoped to
        # the logged-in user's own tenant. This is what stops a Faculty of
        # IT user from ever seeing another faculty's lecturer list, even
        # indirectly through the assistant's answer — the query itself
        # never fetches rows outside their tenant in the first place.
        lecturers = (
            Lecturer.objects
            .filter(tenant=request.user.tenant)
            .select_related('department')
        )

        if lecturers.exists():
            lecturer_lines = "\n".join(
                f"- {l.title} {l.name} ({l.department.name}"
                + (f", specializes in {l.specialization}" if l.specialization else "")
                + ")"
                for l in lecturers
            )
        else:
            # request.user.tenant can be None (e.g. your superuser, created
            # via createsuperuser, isn't tied to any faculty) — handle that
            # gracefully instead of crashing or sending Gemini an empty prompt.
            lecturer_lines = "(No lecturer data available for this account's tenant.)"

        # RAG step 2: hand Gemini the real data alongside the question, and
        # explicitly instruct it to only answer from that data. This is
        # what stops it from inventing plausible-sounding but completely
        # fake lecturer details it was never actually given.
        prompt = (
            f"Here is the current list of lecturers:\n{lecturer_lines}\n\n"
            f"Student question: {message}\n\n"
            "Answer using ONLY the lecturer information above. "
            "If the answer isn't in the data provided, say you don't have that information."
        )

        # Created here, not at module import time — creating it eagerly at
        # import would mean Django can't even run `manage.py migrate` or
        # `makemigrations` without a valid GEMINI_API_KEY present, since
        # those commands import this file too. This broke CI: no .env file
        # exists there, so the key is None and the client constructor
        # throws immediately, crashing every management command, not just
        # requests to this view.
        genai_client = genai.Client(api_key=settings.GEMINI_API_KEY)
        response = genai_client.models.generate_content(
            model="gemini-3.6-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                # Defines the assistant's persona/behavior — kept separate
                # from the actual data, which lives in the prompt above.
                system_instruction=(
                    "You are Lectra Academic Copilot, assisting university "
                    "students with course information, schedules, and "
                    "faculty inquiries. Be concise and factual."
                ),
            ),
        )

        return Response({"reply": response.text})
