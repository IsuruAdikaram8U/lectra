from rest_framework import serializers

from academics.models import Hall, Lecturer, Module, StudentGroup
from academics.serializers import TenantValidationMixin
from scheduling.clash_detection import detect_clashes
from scheduling.models import ScheduleEntry, Timetable


class ScheduleEntrySerializer(TenantValidationMixin, serializers.ModelSerializer):
    module_code = serializers.CharField(source="module.code", read_only=True, default=None)
    module_title = serializers.CharField(source="module.title", read_only=True, default=None)
    lecturer_name = serializers.SerializerMethodField()
    hall_code = serializers.CharField(source="hall.code", read_only=True, default=None)
    hall_name = serializers.CharField(source="hall.name", read_only=True, default=None)
    student_group_names = serializers.SerializerMethodField()

    class Meta:
        model = ScheduleEntry
        fields = [
            "id",
            "timetable",
            "module",
            "module_code",
            "module_title",
            "event_name",
            "lecturer",
            "lecturer_name",
            "hall",
            "hall_code",
            "hall_name",
            "student_groups",
            "student_group_names",
            "is_online",
            "session_type",
            "day_of_week",
            "start_time",
            "end_time",
        ]

    def get_lecturer_name(self, obj) -> str | None:
        if obj.lecturer:
            return f"{obj.lecturer.title} {obj.lecturer.name}"
        return None

    def get_student_group_names(self, obj) -> list[str]:
        return [g.name for g in obj.student_groups.all()]

    def validate_timetable(self, value):
        return self._validate_same_tenant(value, "timetable")

    def validate_module(self, value):
        return self._validate_same_tenant(value, "module")

    def validate_lecturer(self, value):
        return self._validate_same_tenant(value, "lecturer")

    def validate_hall(self, value):
        return self._validate_same_tenant(value, "hall")

    def validate_student_groups(self, value):
        for group in value:
            self._validate_same_tenant(group, "student_groups")
        return value

    def validate(self, attrs):
        timetable = attrs.get("timetable", getattr(self.instance, "timetable", None))
        module = attrs.get("module", getattr(self.instance, "module", None))
        event_name = attrs.get("event_name", getattr(self.instance, "event_name", None))
        lecturer = attrs.get("lecturer", getattr(self.instance, "lecturer", None))
        hall = attrs.get("hall", getattr(self.instance, "hall", None))
        is_online = attrs.get("is_online", getattr(self.instance, "is_online", False))
        day_of_week = attrs.get("day_of_week", getattr(self.instance, "day_of_week", None))
        start_time = attrs.get("start_time", getattr(self.instance, "start_time", None))
        end_time = attrs.get("end_time", getattr(self.instance, "end_time", None))
        student_groups = attrs.get("student_groups")
        if student_groups is None and self.instance is not None:
            student_groups = list(self.instance.student_groups.all())

        # Basic structural & model rules (mirrors ScheduleEntry.clean())
        if module is None and not (event_name and event_name.strip()):
            raise serializers.ValidationError(
                {"event_name": "event_name is required when module is not set."}
            )
        if is_online and hall is not None:
            raise serializers.ValidationError({"hall": "hall must be empty when is_online is True."})
        if not is_online and hall is None:
            raise serializers.ValidationError({"hall": "hall is required when is_online is False."})
        if start_time and end_time and start_time >= end_time:
            raise serializers.ValidationError({"end_time": "end_time must be after start_time."})

        # Real-time Clash Detection
        tenant = self._get_request_tenant() or getattr(timetable, "tenant", None)
        clashes = detect_clashes(
            tenant=tenant,
            timetable=timetable,
            day_of_week=day_of_week,
            start_time=start_time,
            end_time=end_time,
            is_online=is_online,
            hall=hall,
            lecturer=lecturer,
            module=module,
            student_groups=student_groups,
            exclude_entry_id=self.instance.id if self.instance else None,
        )
        if clashes:
            raise serializers.ValidationError({"clashes": clashes})

        return attrs


class TimetableSerializer(TenantValidationMixin, serializers.ModelSerializer):
    batch_name = serializers.CharField(source="batch.name", read_only=True)
    degree_code = serializers.CharField(source="degree_program.code", read_only=True)
    entry_count = serializers.SerializerMethodField()

    class Meta:
        model = Timetable
        fields = [
            "id",
            "batch",
            "batch_name",
            "degree_program",
            "degree_code",
            "version",
            "name",
            "status",
            "valid_from",
            "valid_to",
            "entry_count",
        ]
        read_only_fields = ["version"]

    def get_entry_count(self, obj) -> int:
        return obj.entries.count()

    def validate_batch(self, value):
        return self._validate_same_tenant(value, "batch")

    def validate_degree_program(self, value):
        return self._validate_same_tenant(value, "degree_program")

    def validate(self, attrs):
        valid_from = attrs.get("valid_from", getattr(self.instance, "valid_from", None))
        valid_to = attrs.get("valid_to", getattr(self.instance, "valid_to", None))
        if valid_from and valid_to and valid_from > valid_to:
            raise serializers.ValidationError({"valid_to": "valid_to must be on or after valid_from."})
        return attrs


class TimetableDetailSerializer(TimetableSerializer):
    """Includes full nested ScheduleEntry list for the weekly timetable grid UI."""

    entries = ScheduleEntrySerializer(many=True, read_only=True)

    class Meta(TimetableSerializer.Meta):
        fields = TimetableSerializer.Meta.fields + ["entries"]


class ClashCheckRequestSerializer(TenantValidationMixin, serializers.Serializer):
    """Dry-run payload for live clash preview before saving a ScheduleEntry."""

    timetable = serializers.PrimaryKeyRelatedField(queryset=Timetable.objects.all())
    module = serializers.PrimaryKeyRelatedField(queryset=Module.objects.all(), required=False, allow_null=True)
    lecturer = serializers.PrimaryKeyRelatedField(queryset=Lecturer.objects.all(), required=False, allow_null=True)
    hall = serializers.PrimaryKeyRelatedField(queryset=Hall.objects.all(), required=False, allow_null=True)
    student_groups = serializers.PrimaryKeyRelatedField(
        queryset=StudentGroup.objects.all(), many=True, required=False, default=list
    )
    is_online = serializers.BooleanField(default=False)
    day_of_week = serializers.ChoiceField(choices=ScheduleEntry.DayOfWeek.choices)
    start_time = serializers.TimeField()
    end_time = serializers.TimeField()
    exclude_entry_id = serializers.IntegerField(required=False, allow_null=True)

    def validate_timetable(self, value):
        return self._validate_same_tenant(value, "timetable")

    def validate_module(self, value):
        return self._validate_same_tenant(value, "module")

    def validate_lecturer(self, value):
        return self._validate_same_tenant(value, "lecturer")

    def validate_hall(self, value):
        return self._validate_same_tenant(value, "hall")

    def validate_student_groups(self, value):
        for group in value:
            self._validate_same_tenant(group, "student_groups")
        return value

    def validate(self, attrs):
        if attrs["start_time"] >= attrs["end_time"]:
            raise serializers.ValidationError({"end_time": "end_time must be after start_time."})
        return attrs
