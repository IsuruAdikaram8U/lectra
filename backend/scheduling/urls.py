from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (
    ClashCheckView,
    FreeHallsView,
    ScheduleEntryViewSet,
    TimetableViewSet,
)

router = DefaultRouter()
router.register("timetables", TimetableViewSet, basename="timetable")
router.register("entries", ScheduleEntryViewSet, basename="schedule-entry")

urlpatterns = [
    path("check-clashes/", ClashCheckView.as_view(), name="check-clashes"),
    path("free-halls/", FreeHallsView.as_view(), name="free-halls"),
] + router.urls
