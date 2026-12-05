"""
Real-time Clash Detection Engine for Lectra scheduling.

Validates a candidate ScheduleEntry against existing entries and academic
constraints within the same tenant:
  1. HALL_CLASH            — Physical hall double-booked at overlapping time.
  2. LECTURER_CLASH        — Lecturer assigned to two different classes at once.
  3. STUDENT_GROUP_CLASH   — Same student group scheduled for two overlapping sessions.
  4. CAPACITY_EXCEEDED     — Total attendees exceed Hall.usable_capacity.
  5. HALL_TYPE_MISMATCH    — Practical module placed in wrong HallType.
  6. LECTURER_UNAVAILABLE  — Lecturer has an explicit blocked availability window.
"""

from django.db.models import Q

from academics.models import LecturerAvailability
from scheduling.models import ScheduleEntry, Timetable


def _is_shared_cross_degree_session(existing, *, timetable, module, lecturer, hall, start_time, end_time):
    """
    Allows genuinely shared cross-degree lectures (see scheduling/models.py):
    same module, lecturer, hall, and exact time slot across two DIFFERENT timetables.
    """
    return (
        timetable is not None
        and existing.timetable_id != timetable.id
        and module is not None
        and existing.module_id == module.id
        and lecturer is not None
        and existing.lecturer_id == lecturer.id
        and hall is not None
        and existing.hall_id == hall.id
        and existing.start_time == start_time
        and existing.end_time == end_time
    )


def detect_clashes(
    *,
    tenant,
    timetable,
    day_of_week,
    start_time,
    end_time,
    is_online=False,
    hall=None,
    lecturer=None,
    module=None,
    student_groups=None,
    exclude_entry_id=None,
):
    """
    Returns a list of structured clash dicts:
        [{"type": "...", "message": "...", "conflicting_entry_id": int | None}, ...]
    An empty list means the slot is completely clash-free.
    """
    clashes = []
    groups = list(student_groups or [])

    if not tenant or not timetable or not day_of_week or not start_time or not end_time:
        return clashes

    # Compare against: (a) entries in the SAME timetable, and
    # (b) entries in any PUBLISHED timetable in this tenant whose date window overlaps.
    overlapping_timetables_q = Q(timetable=timetable) | Q(
        timetable__status=Timetable.Status.PUBLISHED,
        timetable__valid_from__lte=timetable.valid_to,
        timetable__valid_to__gte=timetable.valid_from,
    )

    overlapping_entries = (
        ScheduleEntry.objects
        .filter(tenant=tenant, day_of_week=day_of_week)
        .filter(overlapping_timetables_q)
        .filter(start_time__lt=end_time, end_time__gt=start_time)
        .select_related("timetable", "timetable__batch", "timetable__degree_program", "module", "hall", "lecturer")
        .prefetch_related("student_groups")
    )
    if exclude_entry_id is not None:
        overlapping_entries = overlapping_entries.exclude(pk=exclude_entry_id)

    overlapping_list = list(overlapping_entries)

    # 1. Hall double-booking check
    if not is_online and hall is not None:
        for existing in overlapping_list:
            if existing.hall_id == hall.id and not _is_shared_cross_degree_session(
                existing,
                timetable=timetable,
                module=module,
                lecturer=lecturer,
                hall=hall,
                start_time=start_time,
                end_time=end_time,
            ):
                clashes.append({
                    "type": "HALL_CLASH",
                    "message": (
                        f"Hall {hall.code} is already booked on {day_of_week} "
                        f"{existing.start_time.strftime('%H:%M')}-{existing.end_time.strftime('%H:%M')} "
                        f"for {existing} ({existing.timetable})."
                    ),
                    "conflicting_entry_id": existing.id,
                })

    # 2. Lecturer double-booking check
    if lecturer is not None:
        for existing in overlapping_list:
            if existing.lecturer_id == lecturer.id and not _is_shared_cross_degree_session(
                existing,
                timetable=timetable,
                module=module,
                lecturer=lecturer,
                hall=hall,
                start_time=start_time,
                end_time=end_time,
            ):
                clashes.append({
                    "type": "LECTURER_CLASH",
                    "message": (
                        f"{lecturer} is already teaching {existing} "
                        f"on {day_of_week} {existing.start_time.strftime('%H:%M')}-{existing.end_time.strftime('%H:%M')} "
                        f"({existing.timetable})."
                    ),
                    "conflicting_entry_id": existing.id,
                })

    # 3. Student group overlap check
    if groups:
        group_ids = {g.id for g in groups}
        for existing in overlapping_list:
            existing_group_ids = {g.id for g in existing.student_groups.all()}
            conflicting_ids = group_ids & existing_group_ids
            if conflicting_ids:
                conflict_names = ", ".join(g.name for g in groups if g.id in conflicting_ids)
                clashes.append({
                    "type": "STUDENT_GROUP_CLASH",
                    "message": (
                        f"Student group(s) {conflict_names} already have {existing} "
                        f"on {day_of_week} {existing.start_time.strftime('%H:%M')}-{existing.end_time.strftime('%H:%M')}."
                    ),
                    "conflicting_entry_id": existing.id,
                })

    # 4. Hall usable_capacity check (never uses total_capacity)
    if not is_online and hall is not None and groups:
        total_students = sum(g.total_students for g in groups)
        if total_students > hall.usable_capacity:
            clashes.append({
                "type": "CAPACITY_EXCEEDED",
                "message": (
                    f"Total students ({total_students}) exceed {hall.code}'s usable capacity "
                    f"({hall.usable_capacity})."
                ),
                "conflicting_entry_id": None,
            })

    # 5. Required hall type check (e.g., computer/hardware lab modules)
    if not is_online and hall is not None and module is not None and module.required_hall_type:
        if hall.hall_type != module.required_hall_type:
            clashes.append({
                "type": "HALL_TYPE_MISMATCH",
                "message": (
                    f"Module {module.code} requires a {module.get_required_hall_type_display()}, "
                    f"but {hall.code} is a {hall.get_hall_type_display()}."
                ),
                "conflicting_entry_id": None,
            })

    # 6. Lecturer blocked availability window check
    if lecturer is not None:
        blocked_windows = LecturerAvailability.objects.filter(
            lecturer=lecturer,
            day_of_week=day_of_week,
            is_available=False,
            start_time__lt=end_time,
            end_time__gt=start_time,
        )
        for window in blocked_windows:
            clashes.append({
                "type": "LECTURER_UNAVAILABLE",
                "message": (
                    f"{lecturer} is marked unavailable on {day_of_week} "
                    f"{window.start_time.strftime('%H:%M')}-{window.end_time.strftime('%H:%M')}."
                ),
                "conflicting_entry_id": None,
            })

    return clashes
