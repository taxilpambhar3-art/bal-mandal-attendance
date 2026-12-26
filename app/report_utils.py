from __future__ import annotations

from datetime import date, timedelta
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, joinedload

from .models import Attendance, BalMandal, Child, Event, User
from .weeks import ist_today


def subtract_months_start(ref_date: date, months: int) -> date:
    """Return the first day of the month `(months - 1)` months prior to `ref_date`."""
    m = max(1, min(int(months), 24))
    year = ref_date.year
    month = ref_date.month - (m - 1)
    while month <= 0:
        month += 12
        year -= 1
    return date(year, month, 1)


def _last_8_week_windows(today: date) -> list[tuple[date, date, str]]:
    """
    Build 8 chronological Monday-to-Sunday week windows ending with the current week.
    """
    current_week_start = today - timedelta(days=today.weekday())
    windows: list[tuple[date, date, str]] = []
    for i in range(7, -1, -1):
        w_start = current_week_start - timedelta(days=7 * i)
        w_end = w_start + timedelta(days=6)
        label = w_start.strftime("%d %b")
        windows.append((w_start, w_end, label))
    return windows


def compute_child_last_8_weeks(db: Session, child: Child) -> dict:
    """Compute a child's attendance across the last 8 weeks."""
    today = ist_today()
    windows = _last_8_week_windows(today)
    earliest = windows[0][0]
    latest = windows[-1][1]

    mandal_dates = set()
    if child.bal_mandal_id:
        rows = (
            db.query(Attendance.attendance_date)
            .filter(
                Attendance.bal_mandal_id == child.bal_mandal_id,
                Attendance.attendance_date >= earliest,
                Attendance.attendance_date <= latest,
            )
            .distinct()
            .all()
        )
        mandal_dates = {r[0] for r in rows if r[0]}

    child_present_dates = set()
    c_rows = (
        db.query(Attendance.attendance_date)
        .filter(
            Attendance.child_id == child.id,
            Attendance.status == "present",
            Attendance.attendance_date >= earliest,
            Attendance.attendance_date <= latest,
        )
        .distinct()
        .all()
    )
    child_present_dates = {r[0] for r in c_rows if r[0]}

    weeks = []
    present_8w = 0
    absent_8w = 0
    sessions_8w = 0

    for idx, (w_start, w_end, label) in enumerate(windows, start=1):
        had_mandal_session = any(w_start <= d <= w_end for d in mandal_dates)
        was_present = any(w_start <= d <= w_end for d in child_present_dates)
        if was_present:
            status = "present"
            present_8w += 1
            sessions_8w += 1
        elif had_mandal_session:
            status = "absent"
            absent_8w += 1
            sessions_8w += 1
        else:
            status = "no_session"

        weeks.append(
            {
                "index": idx,
                "label": label,
                "range_str": f"{w_start.strftime('%d %b')} – {w_end.strftime('%d %b')}",
                "status": status,
            }
        )

    rate_8w = round((present_8w / sessions_8w) * 100, 1) if sessions_8w else 0.0
    return {
        "weeks": weeks,
        "present_8w": present_8w,
        "absent_8w": absent_8w,
        "sessions_8w": sessions_8w,
        "rate_8w": rate_8w,
    }


def compute_multi_month_summary(
    db: Session,
    bal_mandal_ids: list[int],
    months: int = 3,
    search_q: str = "",
) -> dict:
    """
    Compute per-child present/absent counts across the last N months, plus 8-week breakdown.
    """
    today = ist_today()
    months_val = max(1, min(int(months or 3), 24))
    start_date = subtract_months_start(today, months_val)
    end_date = today

    if not bal_mandal_ids:
        return {
            "months": months_val,
            "start_date": start_date,
            "end_date": end_date,
            "rows": [],
            "week_headers": [w[2] for w in _last_8_week_windows(today)],
            "total_children": 0,
            "total_present": 0,
            "total_absent": 0,
            "avg_rate": 0.0,
        }

    children_q = (
        db.query(Child)
        .options(joinedload(Child.bal_mandal).joinedload(BalMandal.branch))
        .filter(Child.bal_mandal_id.in_(bal_mandal_ids), Child.is_active.is_(True))
    )
    if search_q and search_q.strip():
        term = f"%{search_q.strip()}%"
        children_q = children_q.filter(
            (Child.name.ilike(term))
            | (Child.child_code.ilike(term))
            | (Child.mobile_number.ilike(term))
            | (Child.zone.ilike(term))
            | (Child.leader_name.ilike(term))
        )
    children = children_q.order_by(Child.name).all()

    # Fetch distinct session dates per mandal within the multi-month window
    mandal_session_dates: dict[int, set[date]] = {bm_id: set() for bm_id in bal_mandal_ids}
    windows_8w = _last_8_week_windows(today)
    earliest_8w = windows_8w[0][0]
    query_start = min(start_date, earliest_8w)

    session_rows = (
        db.query(Attendance.bal_mandal_id, Attendance.attendance_date)
        .filter(
            Attendance.bal_mandal_id.in_(bal_mandal_ids),
            Attendance.attendance_date >= query_start,
            Attendance.attendance_date <= end_date,
        )
        .distinct()
        .all()
    )
    mandal_all_dates_8w: dict[int, set[date]] = {bm_id: set() for bm_id in bal_mandal_ids}
    for bm_id, att_d in session_rows:
        if bm_id in mandal_session_dates and att_d:
            if start_date <= att_d <= end_date:
                mandal_session_dates[bm_id].add(att_d)
            if earliest_8w <= att_d <= end_date:
                mandal_all_dates_8w[bm_id].add(att_d)

    # Fetch present dates for matched children
    child_ids = [c.id for c in children]
    child_dates_map: dict[int, set[date]] = {cid: set() for cid in child_ids}
    if child_ids:
        att_rows = (
            db.query(Attendance.child_id, Attendance.attendance_date)
            .filter(
                Attendance.child_id.in_(child_ids),
                Attendance.status == "present",
                Attendance.attendance_date >= query_start,
                Attendance.attendance_date <= end_date,
            )
            .distinct()
            .all()
        )
        for cid, att_d in att_rows:
            if cid in child_dates_map and att_d:
                child_dates_map[cid].add(att_d)

    rows = []
    total_present = 0
    total_absent = 0
    total_sessions_sum = 0

    for c in children:
        m_dates = mandal_session_dates.get(c.bal_mandal_id, set())
        total_sessions = len(m_dates)
        c_dates = child_dates_map.get(c.id, set())
        present_in_range = sum(1 for d in c_dates if start_date <= d <= end_date)
        # Ensure present doesn't exceed distinct sessions if event/normal overlapped
        present_cnt = min(present_in_range, total_sessions) if total_sessions else present_in_range
        absent_cnt = max(total_sessions - present_cnt, 0)
        rate = round((present_cnt / total_sessions) * 100, 1) if total_sessions else 0.0

        total_present += present_cnt
        total_absent += absent_cnt
        total_sessions_sum += total_sessions

        # Build 8-week dot statuses
        m_dates_8w = mandal_all_dates_8w.get(c.bal_mandal_id, set())
        w8_list = []
        p8 = 0
        a8 = 0
        for w_start, w_end, label in windows_8w:
            had_session = any(w_start <= d <= w_end for d in m_dates_8w)
            was_present = any(w_start <= d <= w_end for d in c_dates)
            if was_present:
                st = "present"
                p8 += 1
            elif had_session:
                st = "absent"
                a8 += 1
            else:
                st = "no_session"
            w8_list.append({"label": label, "status": st})

        rows.append(
            {
                "child": c,
                "mandal": c.bal_mandal,
                "branch": c.bal_mandal.branch if c.bal_mandal else None,
                "present": present_cnt,
                "absent": absent_cnt,
                "sessions": total_sessions,
                "rate": rate,
                "weeks_8": w8_list,
                "present_8w": p8,
                "absent_8w": a8,
            }
        )

    avg_rate = round((total_present / total_sessions_sum) * 100, 1) if total_sessions_sum else 0.0

    return {
        "months": months_val,
        "start_date": start_date,
        "end_date": end_date,
        "rows": rows,
        "week_headers": [w[2] for w in windows_8w],
        "total_children": len(rows),
        "total_present": total_present,
        "total_absent": total_absent,
        "avg_rate": avg_rate,
    }


def visible_events_filter(user: User, branch_bm_ids: list[int] | None = None):
    """Build the SQLAlchemy filter expression scoping Event rows to those applicable to `user`."""
    statewide = and_(Event.branch_id.is_(None), Event.bal_mandal_id.is_(None))
    if user.role == "branch_admin":
        clauses = [
            statewide,
            Event.created_by_id == user.id,
        ]
        if user.branch_id is not None:
            clauses.append(Event.branch_id == user.branch_id)
        if branch_bm_ids:
            clauses.append(Event.bal_mandal_id.in_(branch_bm_ids))
        return or_(*clauses)

    if user.role == "sanchalak":
        mandal = user.bal_mandal
        branch_id = mandal.branch_id if mandal else None
        clauses = [
            statewide,
            Event.created_by_id == user.id,
        ]
        if user.bal_mandal_id is not None:
            clauses.append(Event.bal_mandal_id == user.bal_mandal_id)
        if branch_id is not None:
            mandal_scope = (
                or_(Event.bal_mandal_id.is_(None), Event.bal_mandal_id == user.bal_mandal_id)
                if user.bal_mandal_id is not None
                else Event.bal_mandal_id.is_(None)
            )
            clauses.append(and_(Event.branch_id == branch_id, mandal_scope))
        return or_(*clauses)

    return Event.id.isnot(None)


def user_can_access_event(db: Session, user: User, evt: Event) -> bool:
    """Return True if `evt` applies to `user` based on role, branch, bal mandal, or creator."""
    if user.role == "super_admin":
        return True
    if evt.created_by_id == user.id:
        return True
    if evt.branch_id is None and evt.bal_mandal_id is None:
        return True

    if user.role == "branch_admin":
        if user.branch_id is None:
            return False
        if evt.branch_id == user.branch_id:
            return True
        if evt.bal_mandal_id is not None:
            mandal = db.get(BalMandal, evt.bal_mandal_id)
            return bool(mandal and mandal.branch_id == user.branch_id)
        return False

    if user.role == "sanchalak":
        if user.bal_mandal_id is not None and evt.bal_mandal_id == user.bal_mandal_id:
            return True
        mandal = user.bal_mandal
        if mandal and evt.branch_id == mandal.branch_id and evt.bal_mandal_id is None:
            return True
        return False

    return False


def user_can_view_event_report(user: User | None, evt: Event | None) -> bool:
    """Return True if user may view event attendance detail/report icon (creator sanchalak, branch admin above them, or super admin)."""
    if not user or not evt:
        return False
    if user.role == "super_admin":
        return True
    if user.role == "sanchalak":
        return evt.created_by_id == user.id
    if user.role == "branch_admin":
        if user.branch_id is None:
            return False
        creator = getattr(evt, "creator", None)
        if not creator or creator.role not in ("branch_admin", "sanchalak"):
            return False
        if evt.created_by_id == user.id:
            return True
        if evt.branch_id == user.branch_id or creator.branch_id == user.branch_id:
            return True
        if evt.bal_mandal and evt.bal_mandal.branch_id == user.branch_id:
            return True
        creator_mandal = getattr(creator, "bal_mandal", None)
        if creator_mandal and creator_mandal.branch_id == user.branch_id:
            return True
        return False
    return False


def build_event_attendance_report(
    db: Session,
    evt: Event,
    scope_bm_ids: list[int] | None,
    filter_bm_ids: list[int] | None = None,
) -> dict:
    """Query present attendance rows and totals for an event within allowed Bal Mandal scopes."""
    target_bm_ids = scope_bm_ids if filter_bm_ids is None else filter_bm_ids
    if target_bm_ids is not None and not target_bm_ids:
        records = []
    else:
        q = (
            db.query(Attendance)
            .options(joinedload(Attendance.child), joinedload(Attendance.bal_mandal))
            .filter(
                Attendance.event_id == evt.id,
                Attendance.status == "present",
            )
        )
        if target_bm_ids is not None:
            q = q.filter(Attendance.bal_mandal_id.in_(target_bm_ids))
        records = q.order_by(Attendance.scanned_at.desc()).all()

    if scope_bm_ids is not None and not scope_bm_ids:
        total_event_present = 0
        total_children = 0
    else:
        present_q = db.query(func.count(Attendance.id)).filter(
            Attendance.event_id == evt.id,
            Attendance.status == "present",
        )
        child_q = db.query(func.count(Child.id)).filter(Child.is_active.is_(True))
        if scope_bm_ids is not None:
            present_q = present_q.filter(Attendance.bal_mandal_id.in_(scope_bm_ids))
            child_q = child_q.filter(Child.bal_mandal_id.in_(scope_bm_ids))
        total_event_present = present_q.scalar() or 0
        total_children = child_q.scalar() or 0

    return {
        "records": records,
        "total_event_present": total_event_present,
        "total_children": total_children,
    }


def count_distinct_present_children(
    db: Session,
    year: int,
    month: int,
    week_number: int,
    bal_mandal_ids: list[int] | None = None,
) -> int:
    """Count distinct active children marked present in a given month/week."""
    if bal_mandal_ids is not None and not bal_mandal_ids:
        return 0
    q = (
        db.query(func.count(func.distinct(Attendance.child_id)))
        .join(Child, Attendance.child_id == Child.id)
        .filter(
            Child.is_active.is_(True),
            Attendance.year == year,
            Attendance.month == month,
            Attendance.week_number == week_number,
            Attendance.status == "present",
        )
    )
    if bal_mandal_ids is not None:
        q = q.filter(Attendance.bal_mandal_id.in_(bal_mandal_ids))
    return q.scalar() or 0


def compute_monthly_report_metrics(
    db: Session,
    bal_mandal_ids: list[int],
    year: int,
    month: int,
    week_filter: int | None = None,
) -> dict:
    """Compute deduplicated weekly and active-session attendance totals without exceeding 100%."""
    if not bal_mandal_ids:
        empty_weeks = [
            {"week": w, "present": 0, "absent": 0, "rate": 0.0, "mandals": 0, "children": 0}
            for w in range(1, 6)
        ]
        return {
            "total_children": 0,
            "present": 0,
            "absent": 0,
            "unique_present": 0,
            "active_sessions": 0,
            "rate": 0.0,
            "week_rows": empty_weeks,
            "mandal_metrics": {},
        }

    active_children = (
        db.query(Child.id, Child.bal_mandal_id)
        .filter(Child.bal_mandal_id.in_(bal_mandal_ids), Child.is_active.is_(True))
        .all()
    )
    active_child_ids = {cid for cid, _ in active_children}
    kids_by_mandal: dict[int, int] = {bm_id: 0 for bm_id in bal_mandal_ids}
    for _, bm_id in active_children:
        if bm_id in kids_by_mandal:
            kids_by_mandal[bm_id] += 1
    total_children = len(active_child_ids)

    week_children: dict[int, set[int]] = {w: set() for w in range(1, 6)}
    mandal_week_children: dict[tuple[int, int], set[int]] = {
        (bm_id, w): set() for bm_id in bal_mandal_ids for w in range(1, 6)
    }
    mandal_unique: dict[int, set[int]] = {bm_id: set() for bm_id in bal_mandal_ids}
    month_unique: set[int] = set()

    if active_child_ids:
        rows = (
            db.query(Attendance.bal_mandal_id, Attendance.week_number, Attendance.child_id)
            .filter(
                Attendance.bal_mandal_id.in_(bal_mandal_ids),
                Attendance.child_id.in_(active_child_ids),
                Attendance.year == year,
                Attendance.month == month,
                Attendance.status == "present",
                Attendance.week_number.between(1, 5),
            )
            .distinct()
            .all()
        )
        for bm_id, w_num, cid in rows:
            if w_num in week_children:
                week_children[w_num].add(cid)
            if (bm_id, w_num) in mandal_week_children:
                mandal_week_children[(bm_id, w_num)].add(cid)
            if bm_id in mandal_unique and (not week_filter or w_num == week_filter):
                mandal_unique[bm_id].add(cid)
            if not week_filter or w_num == week_filter:
                month_unique.add(cid)

    week_rows = []
    for w in range(1, 6):
        p = min(len(week_children[w]), total_children)
        week_rows.append(
            {
                "week": w,
                "present": p,
                "absent": max(total_children - p, 0),
                "rate": min(100.0, round((p / total_children) * 100, 1)) if total_children else 0.0,
                "mandals": len(bal_mandal_ids),
                "children": total_children,
            }
        )

    if week_filter and 1 <= week_filter <= 5:
        selected_row = week_rows[week_filter - 1]
        active_sessions = 1
        present = selected_row["present"]
        absent = selected_row["absent"]
        rate = selected_row["rate"]
    else:
        active_rows = [r for r in week_rows if r["present"] > 0]
        active_sessions = len(active_rows)
        if active_sessions > 0:
            present = sum(r["present"] for r in active_rows)
            absent = sum(r["absent"] for r in active_rows)
            expected_total = total_children * active_sessions
            rate = min(100.0, round((present / expected_total) * 100, 1)) if expected_total else 0.0
        else:
            present = 0
            absent = 0
            rate = 0.0

    unique_present = min(len(month_unique), total_children)

    mandal_metrics: dict[int, dict] = {}
    for bm_id in bal_mandal_ids:
        kids = kids_by_mandal.get(bm_id, 0)
        if week_filter and 1 <= week_filter <= 5:
            m_sessions = 1
            slot_present = min(len(mandal_week_children[(bm_id, week_filter)]), kids)
            unique_m = slot_present
        else:
            m_active_weeks = [w for w in range(1, 6) if mandal_week_children[(bm_id, w)]]
            m_sessions = len(m_active_weeks)
            slot_present = sum(
                min(len(mandal_week_children[(bm_id, w)]), kids) for w in m_active_weeks
            )
            unique_m = min(len(mandal_unique[bm_id]), kids)

        slot_expected = kids * m_sessions
        m_rate = min(100.0, round((slot_present / slot_expected) * 100, 1)) if slot_expected else 0.0
        avg_present = round(slot_present / m_sessions, 1) if m_sessions else 0.0
        mandal_metrics[bm_id] = {
            "children": kids,
            "present": unique_m,
            "unique_present": unique_m,
            "slot_present": slot_present,
            "slot_expected": slot_expected,
            "sessions": m_sessions,
            "avg_present": avg_present,
            "rate": m_rate,
        }

    return {
        "total_children": total_children,
        "present": present,
        "absent": absent,
        "unique_present": unique_present,
        "active_sessions": active_sessions,
        "rate": rate,
        "week_rows": week_rows,
        "mandal_metrics": mandal_metrics,
    }
