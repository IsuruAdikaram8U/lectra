from rest_framework import serializers

from accounts.models import User

from .models import (
    Batch,
    BatchDegreeEnrollment,
    DegreeProgram,
    Department,
    GroupBatchMapping,
    Hall,
    Lecturer,
    LecturerAvailability,
    Module,
    Notice,
    StudentGroup,
)


class TenantValidationMixin:
    """Helpers to ensure related ForeignKeys belong to the requesting user's tenant."""

    def _get_request_tenant(self):
        request = self.context.get("request")
        if request and getattr(request, "user", None) and request.user.is_authenticated:
            return request.user.tenant
        return None

    def _validate_same_tenant(self, obj, field_name):
        tenant = self._get_request_tenant()
        if obj is not None and tenant is not None and getattr(obj, "tenant_id", None) != tenant.id:
            raise serializers.ValidationError(
                f"Selected {field_name} does not belong to your faculty/tenant."
            )
        return obj


class DepartmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Department
        fields = ["id", "code", "name"]


class DegreeProgramSerializer(TenantValidationMixin, serializers.ModelSerializer):
    department_code = serializers.CharField(source="department.code", read_only=True)

    class Meta:
        model = DegreeProgram
        fields = ["id", "department", "department_code", "code", "name"]

    def validate_department(self, value):
        return self._validate_same_tenant(value, "department")


class BatchDegreeEnrollmentSerializer(serializers.ModelSerializer):
    degree_code = serializers.CharField(source="degree_program.code", read_only=True)

    class Meta:
        model = BatchDegreeEnrollment
        fields = ["id", "degree_program", "degree_code", "student_count"]


class BatchSerializer(serializers.ModelSerializer):
    degree_enrollments = BatchDegreeEnrollmentSerializer(many=True, read_only=True)

    class Meta:
        model = Batch
        fields = ["id", "name", "current_semester", "degree_enrollments"]

    def validate_current_semester(self, value):
        if value < 1 or value > 12:
            raise serializers.ValidationError("current_semester must be between 1 and 12.")
        return value


class HallSerializer(serializers.ModelSerializer):
    class Meta:
        model = Hall
        fields = [
            "id",
            "code",
            "name",
            "hall_type",
            "total_capacity",
            "usable_capacity",
            "has_projector",
        ]

    def validate(self, attrs):
        total = attrs.get("total_capacity", getattr(self.instance, "total_capacity", None))
        usable = attrs.get("usable_capacity", getattr(self.instance, "usable_capacity", None))
        if total is not None and total < 1:
            raise serializers.ValidationError({"total_capacity": "Total capacity must be at least 1."})
        if usable is not None and usable < 0:
            raise serializers.ValidationError({"usable_capacity": "Usable capacity cannot be negative."})
        if total is not None and usable is not None and usable > total:
            raise serializers.ValidationError(
                {"usable_capacity": "Usable capacity cannot exceed total capacity."}
            )
        return attrs


class ModuleSerializer(TenantValidationMixin, serializers.ModelSerializer):
    department_code = serializers.CharField(source="department.code", read_only=True)
    degree_programs = serializers.SerializerMethodField()
    lecturers = serializers.SerializerMethodField()

    class Meta:
        model = Module
        fields = [
            "id",
            "department",
            "department_code",
            "code",
            "title",
            "credits",
            "semester",
            "is_practical",
            "required_hall_type",
            "degree_programs",
            "lecturers",
        ]

    def get_degree_programs(self, obj) -> list[str]:
        return [m.degree_program.code for m in obj.degree_mappings.all()]

    def get_lecturers(self, obj) -> list[str]:
        return [f"{ml.lecturer.title} {ml.lecturer.name}" for ml in obj.module_lecturers.all()]

    def validate_department(self, value):
        return self._validate_same_tenant(value, "department")


class LecturerSerializer(TenantValidationMixin, serializers.ModelSerializer):
    department_code = serializers.CharField(source="department.code", read_only=True)
    uom_email = serializers.EmailField(source="user.uom_email", read_only=True)

    class Meta:
        model = Lecturer
        fields = [
            "id",
            "user",
            "uom_email",
            "department",
            "department_code",
            "title",
            "name",
            "specialization",
        ]

    def validate_department(self, value):
        return self._validate_same_tenant(value, "department")

    def validate_user(self, value):
        return self._validate_same_tenant(value, "user")


class LecturerAvailabilitySerializer(TenantValidationMixin, serializers.ModelSerializer):
    lecturer_name = serializers.SerializerMethodField()

    class Meta:
        model = LecturerAvailability
        fields = [
            "id",
            "lecturer",
            "lecturer_name",
            "day_of_week",
            "start_time",
            "end_time",
            "is_available",
        ]

    def get_lecturer_name(self, obj) -> str:
        return f"{obj.lecturer.title} {obj.lecturer.name}"

    def validate_lecturer(self, value):
        return self._validate_same_tenant(value, "lecturer")

    def validate(self, attrs):
        start = attrs.get("start_time", getattr(self.instance, "start_time", None))
        end = attrs.get("end_time", getattr(self.instance, "end_time", None))
        if start and end and start >= end:
            raise serializers.ValidationError({"end_time": "end_time must be after start_time."})
        return attrs


class GroupBatchMappingSerializer(serializers.ModelSerializer):
    batch_name = serializers.CharField(source="batch.name", read_only=True)

    class Meta:
        model = GroupBatchMapping
        fields = ["id", "batch", "batch_name", "student_count"]


class StudentGroupSerializer(serializers.ModelSerializer):
    batch_mappings = GroupBatchMappingSerializer(many=True, read_only=True)

    class Meta:
        model = StudentGroup
        fields = ["id", "name", "total_students", "batch_mappings"]


MAX_NOTICE_PDF_BYTES = 10 * 1024 * 1024  # 10 MB


class NoticeSerializer(TenantValidationMixin, serializers.ModelSerializer):
    created_by_name = serializers.CharField(source="created_by.username", read_only=True)
    target_batch_names = serializers.SerializerMethodField()
    target_degree_codes = serializers.SerializerMethodField()
    chunk_count = serializers.SerializerMethodField()

    class Meta:
        model = Notice
        fields = [
            "id",
            "title",
            "content",
            "attachment",
            "target_roles",
            "target_batches",
            "target_batch_names",
            "target_degrees",
            "target_degree_codes",
            "created_by",
            "created_by_name",
            "published_at",
            "expires_at",
            "is_active",
            "chunk_count",
        ]
        read_only_fields = ["created_by", "published_at"]

    def get_target_batch_names(self, obj) -> list[str]:
        return [b.name for b in obj.target_batches.all()]

    def get_target_degree_codes(self, obj) -> list[str]:
        return [d.code for d in obj.target_degrees.all()]

    def get_chunk_count(self, obj) -> int:
        return obj.chunks.count()

    def validate_attachment(self, value):
        if value is None:
            return value
        if not value.name.lower().endswith(".pdf"):
            raise serializers.ValidationError("Only PDF attachments (.pdf) are allowed.")
        if value.size > MAX_NOTICE_PDF_BYTES:
            raise serializers.ValidationError("PDF attachment size cannot exceed 10 MB.")
        return value

    def validate_target_roles(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("target_roles must be a list of role strings.")
        valid_roles = set(User.Role.values)
        invalid = [role for role in value if role not in valid_roles]
        if invalid:
            raise serializers.ValidationError(
                f"Invalid roles: {invalid}. Valid choices are: {sorted(valid_roles)}."
            )
        return value

    def validate_target_batches(self, value):
        for batch in value:
            self._validate_same_tenant(batch, "target_batches")
        return value

    def validate_target_degrees(self, value):
        for degree in value:
            self._validate_same_tenant(degree, "target_degrees")
        return value

    def validate(self, attrs):
        content = attrs.get("content", getattr(self.instance, "content", ""))
        attachment = attrs.get("attachment", getattr(self.instance, "attachment", None))
        if not (content and content.strip()) and not attachment:
            raise serializers.ValidationError(
                "Either notice content text or a PDF attachment is required."
            )
        return attrs
