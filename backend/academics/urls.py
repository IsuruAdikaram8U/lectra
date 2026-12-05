from rest_framework.routers import DefaultRouter

from .views import (
    BatchViewSet,
    DegreeProgramViewSet,
    DepartmentViewSet,
    HallViewSet,
    LecturerAvailabilityViewSet,
    LecturerViewSet,
    ModuleViewSet,
    NoticeViewSet,
    StudentGroupViewSet,
)

router = DefaultRouter()
router.register("departments", DepartmentViewSet, basename="department")
router.register("degree-programs", DegreeProgramViewSet, basename="degree-program")
router.register("batches", BatchViewSet, basename="batch")
router.register("halls", HallViewSet, basename="hall")
router.register("modules", ModuleViewSet, basename="module")
router.register("lecturers", LecturerViewSet, basename="lecturer")
router.register("lecturer-availabilities", LecturerAvailabilityViewSet, basename="lecturer-availability")
router.register("student-groups", StudentGroupViewSet, basename="student-group")
router.register("notices", NoticeViewSet, basename="notice")

urlpatterns = router.urls
