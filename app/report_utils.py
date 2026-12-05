from __future__ import annotations

from datetime import date, timedelta
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from .models import Attendance, BalMandal, Child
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
