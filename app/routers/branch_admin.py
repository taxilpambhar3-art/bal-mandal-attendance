from __future__ import annotations
import base64
import uuid
from datetime import date, datetime, timedelta
from datetime import time as time_cls

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from ..auth import hash_password
from ..database import UPLOAD_DIR, get_db
from ..deps import role_required, safe_int
from ..excel_utils import (
    build_attendance_report_xlsx,
    build_multi_month_report_xlsx,
    xlsx_download_response,
)
from ..face_matcher import compare_face_photos
from ..models import Attendance, BalMandal, BusRoute, Child, Event, User
from ..report_utils import (
    build_event_attendance_report,
    compute_monthly_report_metrics,
    compute_multi_month_summary,
    count_distinct_present_children,
    user_can_access_event,
    user_can_view_event_report,
    visible_events_filter,
)
from ..settings_utils import (
    build_manual_attendance_redirect,
    check_child_scan_cooldown,
    format_cooldown_label,
    get_scan_cooldown_minutes,
    record_manual_attendance,
)
from ..weeks import current_week_info, format_dt, gujarati_month, ist_now, ist_today
from ..child_utils import (
    STANDARDS,
    apply_child_filters,
    build_child_filter_options,
    generate_next_child_code,
    parse_dob_strict,
    promote_standard,
    validate_child_form_data,
)

router = APIRouter(prefix="/branch-admin", tags=["branch-admin"])
templates: Jinja2Templates | None = None

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _ctx(request: Request, user: User, **extra):
    return {
        "request": request,
        "user": user,
        "branch": user.branch,
        "active": extra.pop("active", "dashboard"),
        "week": current_week_info(),
        **extra,
    }


from ..child_utils import parse_dob_strict, validate_child_form_data, STANDARDS, save_normalized_face_photo


def _save_data_url(data_url: str, prefix: str = "scan") -> str | None:
    return save_normalized_face_photo(data_url, prefix)


@router.get("/")
@router.get("/dashboard")
def dashboard(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]
    total_children = (
        db.query(Child).filter(Child.bal_mandal_id.in_(bm_ids), Child.is_active.is_(True)).count()
        if bm_ids
        else 0
    )
    total_sanchalaks = (
        db.query(User).filter(User.branch_id == user.branch_id, User.role == "sanchalak").count()
    )
    week = current_week_info()
    present = count_distinct_present_children(db, week["year"], week["month"], week["week_number"], bm_ids) if bm_ids else 0
    rate = min(100, round((present / total_children) * 100)) if total_children else 0

    mandal_rows = []
    for m in mandals:
        kids = db.query(Child).filter(Child.bal_mandal_id == m.id, Child.is_active.is_(True)).count()
        p = count_distinct_present_children(db, week["year"], week["month"], week["week_number"], [m.id])
        sanch = db.query(User).filter(User.bal_mandal_id == m.id, User.role == "sanchalak").first()
        mandal_rows.append(
            {
                "mandal": m,
                "sanchalak": sanch,
                "children": kids,
                "present": p,
                "rate": min(100.0, round((p / kids) * 100, 1)) if kids else 0,
            }
        )

    today_scans = (
        db.query(Attendance)
        .options(
            joinedload(Attendance.child),
            joinedload(Attendance.bal_mandal),
        )
        .filter(
            Attendance.bal_mandal_id.in_(bm_ids),
            Attendance.attendance_date == week["date"],
        )
        .order_by(Attendance.scanned_at.desc())
        .limit(10)
        .all()
        if bm_ids
        else []
    )

    chart_mandals = [
        {
            "id": r["mandal"].id,
            "name": r["mandal"].name,
            "children": r["children"],
            "present": r["present"],
            "rate": r["rate"],
        }
        for r in mandal_rows
    ]

    event_scope = visible_events_filter(user, branch_bm_ids=bm_ids)
    try:
        upcoming_events = (
            db.query(Event)
            .options(joinedload(Event.bal_mandal), joinedload(Event.creator))
            .filter(
                Event.is_active.is_(True),
                Event.is_completed.is_(False),
                Event.event_date >= ist_today(),
                event_scope,
            )
            .order_by(Event.event_date.asc(), Event.event_time.asc())
            .limit(6)
            .all()
        )
    except Exception as e:
        print("Branch admin upcoming events query warning:", e)
        db.rollback()
        upcoming_events = []

    try:
        featured_event = (
            db.query(Event)
            .options(joinedload(Event.bal_mandal), joinedload(Event.creator), joinedload(Event.branch))
            .filter(
                Event.is_active.is_(True),
                Event.is_completed.is_(False),
                Event.event_date >= ist_today(),
                event_scope,
            )
            .order_by(Event.event_date.asc(), Event.event_time.asc())
            .first()
        )
    except Exception as e:
        print("Branch admin featured event query warning:", e)
        db.rollback()
        featured_event = None

    featured_event_stats = None
    if featured_event:
        try:
            bm_ids = [m.id for m in mandals]
            evt_present_count = (
                db.query(func.count(Attendance.id))
                .filter(
                    Attendance.bal_mandal_id.in_(bm_ids),
                    Attendance.event_id == featured_event.id,
                    Attendance.status == "present",
                )
                .scalar()
                or 0
            ) if bm_ids else 0
            featured_event_stats = {
                "present_count": evt_present_count,
                "total_children": total_children,
                "rate": min(round((evt_present_count / total_children) * 100, 1), 100.0) if total_children else 0,
            }
        except Exception as e:
            print("Branch admin featured event stats query warning:", e)
            db.rollback()
            featured_event_stats = None

    return templates.TemplateResponse(
        "branch_admin/dashboard.html",
        _ctx(
            request,
            user,
            active="dashboard",
            total_mandals=len(mandals),
            total_sanchalaks=total_sanchalaks,
            total_children=total_children,
            present=present,
            rate=rate,
            mandal_rows=mandal_rows,
            chart_mandals=chart_mandals,
            today_scans=today_scans,
            upcoming_events=upcoming_events,
            featured_event=featured_event,
            featured_event_stats=featured_event_stats,
            mandals=mandals,
        ),
    )


@router.get("/bal-mandals")
def bal_mandals_list(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    mandals = (
        db.query(BalMandal)
        .filter(BalMandal.branch_id == user.branch_id)
        .order_by(BalMandal.name)
        .all()
    )
    rows = []
    for m in mandals:
        sanch = (
            db.query(User)
            .filter(User.bal_mandal_id == m.id, User.role == "sanchalak")
            .first()
        )
        kids = db.query(Child).filter(Child.bal_mandal_id == m.id, Child.is_active.is_(True)).count()
        rows.append({"mandal": m, "sanchalak": sanch, "children": kids})
    return templates.TemplateResponse(
        "branch_admin/bal_mandals.html",
        _ctx(request, user, active="bal_mandals", rows=rows),
    )


@router.get("/bal-mandals/add")
def bal_mandal_add_form(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
):
    return templates.TemplateResponse(
        "branch_admin/bal_mandal_form.html",
        _ctx(request, user, active="bal_mandals", mandal=None, sanchalak=None, weekdays=WEEKDAYS),
    )


@router.post("/bal-mandals/add")
def bal_mandal_add(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    name: str = Form(...),
    weekday: str = Form(...),
    meeting_time: str = Form(""),
    status: str = Form("Active"),
    sanchalak_name: str = Form(""),
    sanchalak_mobile: str = Form(""),
    sanchalak_username: str = Form(""),
    sanchalak_password: str = Form("scan123"),
):
    mt = None
    if meeting_time:
        hh, mm = meeting_time.split(":")
        mt = time_cls(int(hh), int(mm))
    mandal = BalMandal(
        name=name.strip(),
        branch_id=user.branch_id,
        weekday=weekday,
        meeting_time=mt,
        is_active=status == "Active",
    )
    db.add(mandal)
    db.flush()
    if sanchalak_username.strip():
        db.add(
            User(
                username=sanchalak_username.strip(),
                password_hash=hash_password(sanchalak_password or "scan123"),
                plain_password=sanchalak_password.strip() if sanchalak_password.strip() else "scan123",
                full_name=sanchalak_name.strip() or sanchalak_username.strip(),
                mobile=sanchalak_mobile.strip() or None,
                role="sanchalak",
                branch_id=user.branch_id,
                bal_mandal_id=mandal.id,
            )
        )
    db.commit()
    return RedirectResponse("/branch-admin/bal-mandals", status_code=303)


@router.get("/bal-mandals/{mandal_id}/edit")
def bal_mandal_edit_form(
    mandal_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    mandal = db.get(BalMandal, mandal_id)
    if not mandal or mandal.branch_id != user.branch_id:
        return RedirectResponse("/branch-admin/bal-mandals", status_code=303)
    sanch = (
        db.query(User)
        .filter(User.bal_mandal_id == mandal_id, User.role == "sanchalak")
        .first()
    )
    return templates.TemplateResponse(
        "branch_admin/bal_mandal_form.html",
        _ctx(request, user, active="bal_mandals", mandal=mandal, sanchalak=sanch, weekdays=WEEKDAYS),
    )


@router.post("/bal-mandals/{mandal_id}/edit")
def bal_mandal_edit(
    mandal_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    name: str = Form(...),
    weekday: str = Form(...),
    meeting_time: str = Form(""),
    status: str = Form("Active"),
    sanchalak_name: str = Form(""),
    sanchalak_mobile: str = Form(""),
    sanchalak_username: str = Form(""),
    sanchalak_password: str = Form(""),
):
    mandal = db.get(BalMandal, mandal_id)
    if not mandal or mandal.branch_id != user.branch_id:
        return RedirectResponse("/branch-admin/bal-mandals", status_code=303)
    mandal.name = name.strip()
    mandal.weekday = weekday
    mandal.is_active = status == "Active"
    if meeting_time:
        hh, mm = meeting_time.split(":")
        mandal.meeting_time = time_cls(int(hh), int(mm))

    sanch = (
        db.query(User)
        .filter(User.bal_mandal_id == mandal_id, User.role == "sanchalak")
        .first()
    )
    if sanch:
        if sanchalak_name.strip():
            sanch.full_name = sanchalak_name.strip()
        if sanchalak_mobile.strip():
            sanch.mobile = sanchalak_mobile.strip()
        if sanchalak_username.strip():
            sanch.username = sanchalak_username.strip()
        if sanchalak_password.strip():
            sanch.password_hash = hash_password(sanchalak_password.strip())
            sanch.plain_password = sanchalak_password.strip()
    elif sanchalak_username.strip():
        db.add(
            User(
                username=sanchalak_username.strip(),
                password_hash=hash_password(sanchalak_password or "scan123"),
                plain_password=sanchalak_password.strip() if sanchalak_password.strip() else "scan123",
                full_name=sanchalak_name.strip() or sanchalak_username.strip(),
                mobile=sanchalak_mobile.strip() or None,
                role="sanchalak",
                branch_id=user.branch_id,
                bal_mandal_id=mandal.id,
            )
        )
    db.commit()
    return RedirectResponse("/branch-admin/bal-mandals", status_code=303)


# --- SANCHALAK STAFF MANAGEMENT ---
@router.get("/sanchalaks")
def sanchalaks_list(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    mandal_id: str | None = None,
    q: str | None = None,
):
    m_id = safe_int(mandal_id)
    query = (
        db.query(User)
        .options(joinedload(User.bal_mandal))
        .filter(User.branch_id == user.branch_id, User.role == "sanchalak")
    )
    if m_id:
        query = query.filter(User.bal_mandal_id == m_id)
    if q and q.strip():
        term = f"%{q.strip()}%"
        query = query.filter((User.full_name.ilike(term)) | (User.username.ilike(term)) | (User.mobile.ilike(term)))
    sanchalaks = query.order_by(User.full_name).all()

    week = current_week_info()
    rows = []
    for s in sanchalaks:
        m = s.bal_mandal
        kids_count = db.query(Child).filter(Child.bal_mandal_id == m.id, Child.is_active.is_(True)).count() if m else 0
        present_count = (
            db.query(func.count(Attendance.id))
            .filter(
                Attendance.bal_mandal_id == m.id,
                Attendance.year == week["year"],
                Attendance.month == week["month"],
                Attendance.week_number == week["week_number"],
            )
            .scalar()
            if m
            else 0
        ) or 0
        last_scan = (
            db.query(Attendance)
            .filter(Attendance.bal_mandal_id == m.id)
            .order_by(Attendance.scanned_at.desc())
            .first()
            if m
            else None
        )
        rows.append({
            "sanchalak": s,
            "mandal": m,
            "children_count": kids_count,
            "present_count": present_count,
            "rate": min(round((present_count / kids_count) * 100, 1), 100.0) if kids_count else 0,
            "last_scan": last_scan,
        })
    all_mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    return templates.TemplateResponse(
        "branch_admin/sanchalaks.html",
        _ctx(
            request,
            user,
            active="sanchalaks",
            rows=rows,
            mandals=all_mandals,
            selected_mandal=m_id,
            search_query=q or "",
        ),
    )


# --- CHILDREN DIRECTORY & ENROLLMENT ---
@router.get("/children")
def children_list(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    mandal_id: str | None = None,
    q: str | None = None,
    gender: str | None = None,
    standard: str | None = None,
    position: str | None = None,
    mobile: str | None = None,
    age_min: str | None = None,
    age_max: str | None = None,
    face_status: str | None = None,
    attendance_status: str | None = None,
    uses_bus: str | None = None,
    zone: str | None = None,
    leader: str | None = None,
    address: str | None = None,
    guardian: str | None = None,
):
    m_id = safe_int(mandal_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]

    query = (
        db.query(Child)
        .options(joinedload(Child.bal_mandal))
        .filter(Child.bal_mandal_id.in_(bm_ids), Child.is_active.is_(True))
    )
    if m_id and m_id in bm_ids:
        query = query.filter(Child.bal_mandal_id == m_id)
    query = apply_child_filters(
        query,
        db,
        q=q,
        gender=gender,
        standard=standard,
        position=position,
        mobile=mobile,
        age_min=age_min,
        age_max=age_max,
        face_status=face_status,
        uses_bus=uses_bus,
        zone=zone,
        leader=leader,
        address=address,
        guardian=guardian,
    )
    children = query.order_by(Child.name).all()
    filter_options = build_child_filter_options(db, mandal_ids=bm_ids, branch_id=user.branch_id)

    week = current_week_info()
    rows = []
    for c in children:
        pres_count = (
            db.query(func.count(Attendance.id))
            .filter(
                Attendance.child_id == c.id,
                Attendance.year == week["year"],
                Attendance.month == week["month"],
            )
            .scalar()
            or 0
        )
        if attendance_status == "present" and pres_count <= 0:
            continue
        if attendance_status == "zero" and pres_count > 0:
            continue
        sanch = db.query(User).filter(User.bal_mandal_id == c.bal_mandal_id, User.role == "sanchalak").first()
        rows.append({
            "child": c,
            "mandal": c.bal_mandal,
            "sanchalak": sanch,
            "pres_count": pres_count,
            "rate": min(round((pres_count / max(week["week_number"], 1)) * 100), 100),
        })

    filter_vals = {
        "gender": (gender or "").strip(),
        "standard": (standard or "").strip(),
        "position": (position or "").strip(),
        "mobile": (mobile or "").strip(),
        "age_min": (age_min or "").strip(),
        "age_max": (age_max or "").strip(),
        "face_status": (face_status or "").strip(),
        "attendance_status": (attendance_status or "").strip(),
        "uses_bus": (uses_bus or "").strip(),
        "zone": (zone or "").strip(),
        "city": "",
        "leader": (leader or "").strip(),
        "address": (address or "").strip(),
        "guardian": (guardian or "").strip(),
    }

    return templates.TemplateResponse(
        "branch_admin/children.html",
        _ctx(
            request,
            user,
            active="children",
            rows=rows,
            mandals=mandals,
            selected_mandal=m_id,
            selected_branch=None,
            selected_status="",
            search_query=q or "",
            filter_vals=filter_vals,
            filter_options=filter_options,
        ),
    )


@router.get("/children/add")
def child_add_form(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    mandal_id: str | None = None,
):
    m_id = safe_int(mandal_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id, BalMandal.is_active.is_(True)).all()
    bus_routes = db.query(BusRoute).filter(BusRoute.branch_id == user.branch_id, BusRoute.is_active.is_(True)).order_by(BusRoute.name).all()
    leaders = db.query(User).filter(User.branch_id == user.branch_id, User.role.in_(["branch_admin", "sanchalak"]), User.is_active.is_(True)).order_by(User.full_name).all()
    next_child_code = generate_next_child_code(db)
    return templates.TemplateResponse(
        "branch_admin/child_form.html",
        _ctx(request, user, active="children", mandals=mandals, selected_mandal_id=m_id, standards=STANDARDS, bus_routes=bus_routes, leaders=leaders, next_child_code=next_child_code),
    )


@router.post("/children/add")
def child_add_submit(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    first_name: str = Form(""),
    father_name: str = Form(""),
    surname: str = Form(""),
    name: str = Form(""),
    dob_str: str = Form(""),
    child_code: str = Form(""),
    bal_mandal_id: str = Form(...),
    mobile_number: str = Form(...),
    gender: str = Form("Male"),
    position: str = Form("Student"),
    standard: str = Form(""),
    address: str = Form(""),
    zone: str = Form(""),
    leader_name: str = Form(""),
    uses_bus: bool = Form(False),
    bus_route: str = Form(""),
    photo_data: str = Form(""),
    face_descriptor: str = Form(""),
):
    m_id = safe_int(bal_mandal_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id, BalMandal.is_active.is_(True)).all()
    bus_routes = db.query(BusRoute).filter(BusRoute.branch_id == user.branch_id, BusRoute.is_active.is_(True)).order_by(BusRoute.name).all()
    leaders = db.query(User).filter(User.branch_id == user.branch_id, User.role.in_(["branch_admin", "sanchalak"]), User.is_active.is_(True)).order_by(User.full_name).all()
    mandal = db.get(BalMandal, m_id) if m_id else None
    if not mandal or mandal.branch_id != user.branch_id:
        return RedirectResponse("/branch-admin/children", status_code=303)

    next_child_code = generate_next_child_code(db)
    child_code = (child_code or "").strip() or next_child_code

    form_data = {
        "first_name": first_name,
        "father_name": father_name,
        "surname": surname,
        "dob_str": dob_str,
        "gender": gender,
        "position": position,
        "standard": standard,
        "address": address,
        "zone": zone,
        "leader_name": leader_name,
        "mobile_number": mobile_number,
        "uses_bus": uses_bus,
        "bus_route": bus_route,
        "child_code": child_code,
        "bal_mandal_id": m_id,
    }

    # 1. Server-side validation
    is_valid, err = validate_child_form_data(
        first_name=first_name,
        father_name=father_name,
        surname=surname,
        dob_str=dob_str,
        gender=gender,
        standard=standard,
        mobile_number=mobile_number,
        child_code=child_code,
        bal_mandal_id=m_id,
        uses_bus=uses_bus,
        bus_route=bus_route,
        position=position,
    )
    if not is_valid:
        return templates.TemplateResponse(
            "branch_admin/child_form.html",
            _ctx(request, user, active="children", mandals=mandals, form_data=form_data, selected_mandal_id=m_id, standards=STANDARDS, bus_routes=bus_routes, leaders=leaders, next_child_code=next_child_code, error_msg=err),
        )

    # 2. Check unique child code
    existing = db.query(Child).filter(Child.child_code == child_code.strip()).first()
    if existing:
        return templates.TemplateResponse(
            "branch_admin/child_form.html",
            _ctx(request, user, active="children", mandals=mandals, form_data=form_data, selected_mandal_id=m_id, standards=STANDARDS, bus_routes=bus_routes, leaders=leaders, next_child_code=next_child_code, error_msg=f"Child ID '{child_code}' is already registered. Please generate a unique ID."),
        )

    fn = first_name.strip()
    fath = father_name.strip()
    sn = surname.strip()
    full_name = f"{fn} {fath} {sn}".strip() if (fn or sn) else name.strip()
    dob_dt, dob_clean, calculated_age = parse_dob_strict(dob_str)

    photo = _save_data_url(photo_data, prefix="enroll")
    child = Child(
        name=full_name,
        first_name=fn,
        father_name=fath,
        surname=sn,
        dob=dob_dt,
        dob_str=dob_clean or dob_str.strip(),
        age=calculated_age,
        gender=gender.strip() or "Male",
        position=position.strip() if position else "Student",
        standard=standard.strip(),
        address=address.strip(),
        zone=zone.strip(),
        leader_name=leader_name.strip(),
        guardian_name=fath or None,
        mobile_number=mobile_number.strip(),
        uses_bus=bool(uses_bus),
        bus_route=bus_route.strip() if uses_bus else "",
        child_code=child_code.strip(),
        bal_mandal_id=mandal.id,
        face_photo=photo,
        face_descriptor=face_descriptor.strip() if face_descriptor and face_descriptor.strip().startswith("[") else None,
    )
    db.add(child)
    db.commit()
    return RedirectResponse(f"/branch-admin/children?mandal_id={mandal.id}&enrolled=1", status_code=303)


@router.get("/children/{child_id}/edit")
def child_edit_form(
    child_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    child = db.get(Child, child_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id, BalMandal.is_active.is_(True)).all()
    bm_ids = [m.id for m in mandals]
    if not child or child.bal_mandal_id not in bm_ids:
        return RedirectResponse("/branch-admin/children", status_code=303)

    bus_routes = db.query(BusRoute).filter(BusRoute.branch_id == user.branch_id, BusRoute.is_active.is_(True)).order_by(BusRoute.name).all()
    leaders = db.query(User).filter(User.branch_id == user.branch_id, User.role.in_(["branch_admin", "sanchalak"]), User.is_active.is_(True)).order_by(User.full_name).all()
    return templates.TemplateResponse(
        "branch_admin/child_form.html",
        _ctx(request, user, active="children", mandals=mandals, child=child, selected_mandal_id=child.bal_mandal_id, standards=STANDARDS, bus_routes=bus_routes, leaders=leaders),
    )


@router.post("/children/{child_id}/edit")
def child_edit_submit(
    child_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    first_name: str = Form(""),
    father_name: str = Form(""),
    surname: str = Form(""),
    dob_str: str = Form(""),
    child_code: str = Form(...),
    bal_mandal_id: str = Form(...),
    mobile_number: str = Form(...),
    gender: str = Form("Male"),
    position: str = Form("Student"),
    standard: str = Form(""),
    address: str = Form(""),
    zone: str = Form(""),
    leader_name: str = Form(""),
    uses_bus: bool = Form(False),
    bus_route: str = Form(""),
    photo_data: str = Form(""),
    face_descriptor: str = Form(""),
):
    child = db.get(Child, child_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id, BalMandal.is_active.is_(True)).all()
    bm_ids = [m.id for m in mandals]
    if not child or child.bal_mandal_id not in bm_ids:
        return RedirectResponse("/branch-admin/children", status_code=303)

    bus_routes = db.query(BusRoute).filter(BusRoute.branch_id == user.branch_id, BusRoute.is_active.is_(True)).order_by(BusRoute.name).all()
    leaders = db.query(User).filter(User.branch_id == user.branch_id, User.role.in_(["branch_admin", "sanchalak"]), User.is_active.is_(True)).order_by(User.full_name).all()
    m_id = safe_int(bal_mandal_id)
    is_valid, err = validate_child_form_data(
        first_name=first_name,
        father_name=father_name,
        surname=surname,
        dob_str=dob_str,
        gender=gender,
        standard=standard,
        mobile_number=mobile_number,
        child_code=child_code,
        bal_mandal_id=m_id,
        uses_bus=uses_bus,
        bus_route=bus_route,
        position=position,
    )
    if not is_valid:
        return templates.TemplateResponse(
            "branch_admin/child_form.html",
            _ctx(request, user, active="children", mandals=mandals, child=child, selected_mandal_id=m_id, standards=STANDARDS, bus_routes=bus_routes, leaders=leaders, error_msg=err),
        )

    # Check child_code uniqueness against other records
    existing = db.query(Child).filter(Child.child_code == child_code.strip(), Child.id != child.id).first()
    if existing:
        return templates.TemplateResponse(
            "branch_admin/child_form.html",
            _ctx(request, user, active="children", mandals=mandals, child=child, selected_mandal_id=m_id, standards=STANDARDS, bus_routes=bus_routes, leaders=leaders, error_msg=f"Child ID '{child_code}' is already assigned to another child."),
        )

    fn = first_name.strip()
    fath = father_name.strip()
    sn = surname.strip()
    dob_dt, dob_clean, calculated_age = parse_dob_strict(dob_str)

    child.first_name = fn
    child.father_name = fath
    child.surname = sn
    child.name = f"{fn} {fath} {sn}".strip()
    child.dob = dob_dt
    child.dob_str = dob_clean or dob_str.strip()
    child.age = calculated_age
    child.gender = gender.strip() or "Male"
    child.position = position.strip() if position else "Student"
    child.standard = standard.strip()
    child.address = address.strip()
    child.zone = zone.strip()
    child.leader_name = leader_name.strip()
    child.guardian_name = fath or None
    child.mobile_number = mobile_number.strip()
    child.uses_bus = bool(uses_bus)
    child.bus_route = bus_route.strip() if uses_bus else ""
    child.child_code = child_code.strip()
    child.bal_mandal_id = m_id

    # If new photo captured during edit, update photo
    if photo_data and "," in photo_data:
        new_photo = _save_data_url(photo_data, prefix=f"enroll_c{child.id}")
        if new_photo:
            child.face_photo = new_photo
            if face_descriptor and face_descriptor.strip().startswith("["):
                child.face_descriptor = face_descriptor.strip()
            else:
                child.face_descriptor = None
    elif face_descriptor and face_descriptor.strip().startswith("["):
        child.face_descriptor = face_descriptor.strip()

    db.commit()
    # HISTORY IS PRESERVED: attendance table is untouched!
    return RedirectResponse(f"/branch-admin/children?mandal_id={m_id}&updated=1", status_code=303)


@router.post("/children/promote-standards")
def promote_branch_children_standards(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]
    if not bm_ids:
        return RedirectResponse("/branch-admin/children?promoted=0", status_code=303)
    children = db.query(Child).filter(Child.bal_mandal_id.in_(bm_ids), Child.is_active.is_(True)).all()
    count = 0
    today = ist_today()
    for c in children:
        if c.standard:
            c.standard = promote_standard(c.standard)
            count += 1
        if c.dob:
            c.age = today.year - c.dob.year - ((today.month, today.day) < (c.dob.month, c.dob.day))
    db.commit()
    return RedirectResponse(f"/branch-admin/children?promoted={count}", status_code=303)


@router.post("/children/{child_id}/face")
def update_child_face(
    child_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    photo_data: str = Form(...),
    face_descriptor: str = Form(""),
):
    child = db.get(Child, child_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]
    if not child or child.bal_mandal_id not in bm_ids:
        return RedirectResponse("/branch-admin/children", status_code=303)

    photo = _save_data_url(photo_data, prefix=f"enroll_c{child.id}")
    if photo:
        child.face_photo = photo
        if face_descriptor and face_descriptor.strip().startswith("["):
            child.face_descriptor = face_descriptor.strip()
        else:
            child.face_descriptor = None
        db.commit()
    return RedirectResponse("/branch-admin/children", status_code=303)


# --- FACE SCAN KIOSK ---
@router.get("/face-scan")
def face_scan_view(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    mandal_id: str | None = None,
    event_id: str | None = None,
):
    e_id = safe_int(event_id)
    event = db.get(Event, e_id) if e_id else None

    m_id = safe_int(mandal_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id, BalMandal.is_active.is_(True)).all()
    bm_ids = [m.id for m in mandals]

    active_bm_ids = [m_id] if m_id and m_id in bm_ids else bm_ids

    if event:
        target_date = event.event_date
        week = current_week_info(target_date)
        today_list = (
            db.query(Attendance)
            .options(joinedload(Attendance.child), joinedload(Attendance.bal_mandal))
            .filter(
                Attendance.bal_mandal_id.in_(active_bm_ids),
                Attendance.event_id == event.id,
            )
            .order_by(Attendance.scanned_at.desc())
            .all()
            if active_bm_ids
            else []
        )
    else:
        week = current_week_info()
        today_list = (
            db.query(Attendance)
            .options(joinedload(Attendance.child), joinedload(Attendance.bal_mandal))
            .filter(
                Attendance.bal_mandal_id.in_(active_bm_ids),
                Attendance.attendance_date == week["date"],
            )
            .order_by(Attendance.scanned_at.desc())
            .all()
            if active_bm_ids
            else []
        )

    children = (
        db.query(Child)
        .options(joinedload(Child.bal_mandal))
        .filter(Child.bal_mandal_id.in_(active_bm_ids), Child.is_active.is_(True))
        .order_by(Child.name)
        .all()
        if active_bm_ids
        else []
    )
    present_ids = {a.child_id for a in today_list}
    pending = [c for c in children if c.id not in present_ids]
    selected_mandal = db.get(BalMandal, m_id) if m_id else None
    cooldown_minutes = get_scan_cooldown_minutes(db)
    cooldown_label = format_cooldown_label(cooldown_minutes)

    return templates.TemplateResponse(
        "branch_admin/face_scan.html",
        _ctx(
            request,
            user,
            active="face_scan",
            mandals=mandals,
            selected_mandal=selected_mandal,
            today_list=today_list,
            children=children,
            pending=pending,
            event=event,
            cooldown_minutes=cooldown_minutes,
            cooldown_label=cooldown_label,
        ),
    )


@router.post("/face-scan")
def face_scan_submit(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    photo_data: str = Form(""),
    child_id: str = Form(...),
    mandal_id: str | None = Form(None),
    event_id: str | None = Form(None),
    client_verified: str | None = Form(None),
    client_score: str | None = Form(None),
):
    e_id = safe_int(event_id) or safe_int(request.query_params.get("event_id"))
    event = db.get(Event, e_id) if e_id else None

    if event:
        target_date = event.event_date
        week = current_week_info(target_date)
    else:
        target_date = ist_today()
        week = current_week_info(target_date)

    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]

    m_id = safe_int(mandal_id)
    active_bm_ids = [m_id] if m_id and m_id in bm_ids else bm_ids

    live_photo_name = _save_data_url(photo_data, prefix="scan_live")
    live_path = UPLOAD_DIR / (live_photo_name or "")

    c_ver: bool | None = None
    if client_verified and client_verified.strip():
        c_ver = client_verified.strip().lower() in ("true", "1", "yes")

    parsed_client_score: float | None = None
    if client_score and client_score.strip():
        try:
            parsed_client_score = float(client_score.strip())
        except ValueError:
            parsed_client_score = None

    if not live_photo_name:
        msg = "Photo could not be captured. Please face the camera and try again."
        return JSONResponse({"success": False, "is_match": False, "confidence": 0.0, "message": msg})

    if child_id == "auto":
        candidates = (
            db.query(Child)
            .options(joinedload(Child.bal_mandal))
            .filter(
                Child.bal_mandal_id.in_(active_bm_ids),
                Child.face_photo.isnot(None),
                Child.is_active.is_(True),
            )
            .all()
        )
        if not candidates:
            msg = "No registered child face photos found in this Bal Mandal! Please upload face photos first."
            return JSONResponse({"success": False, "is_match": False, "confidence": 0.0, "message": msg})

        best_child = None
        best_match = None
        best_score = -1.0
        second_score = -1.0

        for cand in candidates:
            enrolled_p = UPLOAD_DIR / cand.face_photo
            res = compare_face_photos(
                live_img_path=live_path,
                enrolled_img_path=enrolled_p,
                threshold=58.0,
            )
            sc = res["confidence"]
            if sc > best_score:
                second_score = best_score
                best_score = sc
                best_match = res
                best_child = cand
            elif sc > second_score:
                second_score = sc

        if best_match and best_match["is_match"] and best_score >= 58.0:
            child = best_child
            match_result = best_match
        else:
            msg = "Face does not match any registered child (Unrecognized Child Face)!"
            return JSONResponse({
                "success": False,
                "is_match": False,
                "confidence": best_score if best_score > 0 else 0.0,
                "child": {
                    "id": best_child.id,
                    "name": best_child.name,
                    "child_code": best_child.child_code,
                    "face_photo": best_child.face_photo,
                } if best_child else None,
                "live_photo": live_photo_name,
                "message": msg,
            })
    else:
        cid = safe_int(child_id)
        if not cid:
            return JSONResponse({"success": False, "message": "Invalid child ID"})
        child = db.get(Child, cid)
        if not child or child.bal_mandal_id not in bm_ids:
            return JSONResponse({"success": False, "message": "Child does not belong to this branch!"})
        if not child.face_photo:
            return JSONResponse({"success": False, "message": "Child face photo is not registered!"})

        enrolled_p = UPLOAD_DIR / child.face_photo
        match_result = compare_face_photos(
            live_img_path=live_path,
            enrolled_img_path=enrolled_p,
            threshold=58.0,
            client_verified=c_ver,
            client_score=parsed_client_score,
        )
        if not match_result["is_match"]:
            return JSONResponse({
                "success": False,
                "is_match": False,
                "confidence": match_result["confidence"],
                "child": {
                    "id": child.id,
                    "name": child.name,
                    "child_code": child.child_code,
                    "face_photo": child.face_photo,
                },
                "live_photo": live_photo_name,
                "message": match_result["message"],
            })

    # Configurable Cooldown Verification (default 2 hours, set by Super Admin)
    cooldown_info = check_child_scan_cooldown(db, child.id, child.name)
    if cooldown_info:
        return JSONResponse({
            "success": False,
            "is_match": True,
            "cooldown_active": True,
            "cooldown_label": cooldown_info["cooldown_label"],
            "cooldown_short": cooldown_info["cooldown_short"],
            "confidence": match_result["confidence"],
            "child": {
                "id": child.id,
                "name": child.name,
                "child_code": child.child_code,
                "face_photo": child.face_photo,
            },
            "live_photo": live_photo_name,
            "last_scanned_at": cooldown_info["last_scanned_at"],
            "next_scan_time": cooldown_info["next_scan_time"],
            "remaining_time": cooldown_info["remaining_time"],
            "message": cooldown_info["message"],
        })

    # Record attendance
    if event:
        existing = (
            db.query(Attendance)
            .filter(
                Attendance.child_id == child.id,
                Attendance.event_id == event.id,
            )
            .first()
        )
    else:
        existing = (
            db.query(Attendance)
            .filter(
                Attendance.child_id == child.id,
                Attendance.attendance_date == week["date"],
                Attendance.event_id.is_(None),
            )
            .first()
        )

    if existing:
        att = existing
        att.scanned_at = ist_now()
        if live_photo_name:
            att.scan_photo = live_photo_name
        att.status = "present"
        att.marked_by = user.id
        if event:
            att.event_id = event.id
            att.attendance_date = target_date
            att.year = week["year"]
            att.month = week["month"]
            att.week_number = week["week_number"]
    else:
        att = Attendance(
            child_id=child.id,
            bal_mandal_id=child.bal_mandal_id,
            event_id=event.id if event else None,
            attendance_date=target_date,
            year=week["year"],
            month=week["month"],
            week_number=week["week_number"],
            scanned_at=ist_now(),
            scan_photo=live_photo_name,
            status="present",
            marked_by=user.id,
        )
        db.add(att)
    db.commit()

    if event:
        today_total = (
            db.query(Attendance)
            .filter(
                Attendance.bal_mandal_id.in_(active_bm_ids),
                Attendance.event_id == event.id,
                Attendance.status == "present",
            )
            .count()
        )
    else:
        today_total = (
            db.query(Attendance)
            .filter(
                Attendance.bal_mandal_id.in_(active_bm_ids),
                Attendance.attendance_date == week["date"],
                Attendance.status == "present",
            )
            .count()
        )
    return JSONResponse({
        "success": True,
        "is_match": True,
        "confidence": match_result["confidence"],
        "attendance_id": att.id,
        "event_id": event.id if event else None,
        "child": {
            "id": child.id,
            "name": child.name,
            "child_code": child.child_code,
            "age": child.age,
            "guardian_name": child.guardian_name,
            "mobile_number": child.mobile_number or "",
            "face_photo": child.face_photo,
            "mandal_name": child.bal_mandal.name if child.bal_mandal else "",
        },
        "live_photo": live_photo_name,
        "scanned_at_str": format_dt(att.scanned_at),
        "today_total": today_total,
        "message": f"Attendance marked for {child.name}!" + (f" ({event.title})" if event else ""),
    })


@router.post("/manual-attendance")
def manual_attendance_submit(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    child_id: str = Form(...),
    next_url: str = Form(""),
):
    cid = safe_int(child_id)
    if not cid:
        fallback = next_url if next_url.startswith("/branch-admin/") and not next_url.startswith("//") else "/branch-admin/face-scan"
        return RedirectResponse(fallback, status_code=303)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]
    child = db.get(Child, cid)
    if not child or child.bal_mandal_id not in bm_ids:
        fallback = next_url if next_url.startswith("/branch-admin/") and not next_url.startswith("//") else "/branch-admin/face-scan"
        return RedirectResponse(fallback, status_code=303)

    status, _att, cooldown_info = record_manual_attendance(db, user.id, child.id, child.bal_mandal_id, child.name)
    inline_url = build_manual_attendance_redirect(next_url, "/branch-admin/", status, child.name, cooldown_info)
    if inline_url:
        return RedirectResponse(inline_url, status_code=303)
    if status == "cooldown":
        return RedirectResponse("/branch-admin/face-scan?cooldown=1", status_code=303)
    return RedirectResponse("/branch-admin/face-scan", status_code=303)


# --- LIVE ATTENDANCE SCANS LOG ---
@router.get("/attendance")
def attendance_history(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    mandal_id: str | None = None,
    scan_date: str | None = None,
):
    m_id = safe_int(mandal_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]

    query = (
        db.query(Attendance)
        .options(
            joinedload(Attendance.child),
            joinedload(Attendance.bal_mandal),
        )
        .filter(Attendance.bal_mandal_id.in_(bm_ids))
    )
    if m_id and m_id in bm_ids:
        query = query.filter(Attendance.bal_mandal_id == m_id)
    if scan_date and scan_date.strip():
        try:
            d = date.fromisoformat(scan_date.strip())
            query = query.filter(Attendance.attendance_date == d)
        except ValueError:
            pass

    scans = query.order_by(Attendance.scanned_at.desc()).limit(150).all()
    return templates.TemplateResponse(
        "branch_admin/attendance.html",
        _ctx(
            request,
            user,
            active="attendance",
            scans=scans,
            mandals=mandals,
            selected_mandal=m_id,
            selected_date=scan_date or "",
        ),
    )


@router.post("/attendance/{att_id}/delete")
def delete_attendance(
    att_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]
    att = db.get(Attendance, att_id)
    if att and att.bal_mandal_id in bm_ids:
        db.delete(att)
        db.commit()
    return RedirectResponse("/branch-admin/attendance", status_code=303)


# --- TOP ATTENDEES ---
@router.get("/top-attendees")
def top_attendees(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    mandal_id: str | None = None,
    year: str | None = None,
    month: str | None = None,
):
    info = current_week_info()
    year_val = safe_int(year) or info["year"]
    month_val = safe_int(month) or info["month"]
    m_id = safe_int(mandal_id)

    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]
    active_bm_ids = [m_id] if m_id and m_id in bm_ids else bm_ids

    children = (
        db.query(Child)
        .options(joinedload(Child.bal_mandal))
        .filter(Child.bal_mandal_id.in_(active_bm_ids), Child.is_active.is_(True))
        .all()
        if active_bm_ids
        else []
    )
    ranking = []
    for c in children:
        count = (
            db.query(func.count(Attendance.id))
            .filter(
                Attendance.child_id == c.id,
                Attendance.year == year_val,
                Attendance.month == month_val,
            )
            .scalar()
            or 0
        )
        ranking.append({"child": c, "count": count, "mandal": c.bal_mandal})
    ranking.sort(key=lambda r: r["count"], reverse=True)

    return templates.TemplateResponse(
        "branch_admin/top_attendees.html",
        _ctx(
            request,
            user,
            active="top",
            ranking=ranking,
            mandals=mandals,
            selected_mandal=m_id,
            year=year_val,
            month=month_val,
            month_label=f"{gujarati_month(month_val)} {year_val}",
        ),
    )


def _collect_branch_report_data(
    request: Request,
    user: User,
    db: Session,
    type: str | None,
    year: str | None,
    month: str | None,
    week: str | None,
    mandal_id: str | None,
) -> dict:
    info = current_week_info()
    year_val = safe_int(year) or info["year"]
    month_val = safe_int(month) or info["month"]
    week_val = safe_int(week)
    m_id = safe_int(mandal_id)
    report_type = type or request.query_params.get("type") or ("weekly" if week_val else "monthly")

    if report_type in ("weekly", "week") and not week_val:
        week_val = info["week_number"] if month_val == info["month"] and year_val == info["year"] else 1

    mandals = db.query(BalMandal).options(joinedload(BalMandal.branch), joinedload(BalMandal.sanchalak)).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]
    active_bm_ids = [m_id] if m_id and m_id in bm_ids else bm_ids

    metrics = compute_monthly_report_metrics(
        db,
        active_bm_ids,
        year_val,
        month_val,
        week_filter=week_val,
    )

    comparison = []
    chart_comparison = []
    breakdown_rows = []
    target_mandals = [m for m in mandals if m.id in active_bm_ids]

    for m in target_mandals:
        m_stat = metrics["mandal_metrics"].get(m.id, {})
        comparison.append(
            {
                "mandal": m,
                "children": m_stat.get("children", 0),
                "present": m_stat.get("present", 0),
                "slot_present": m_stat.get("slot_present", 0),
                "slot_expected": m_stat.get("slot_expected", 0),
                "sessions": m_stat.get("sessions", 0),
                "avg_present": m_stat.get("avg_present", 0.0),
                "rate": m_stat.get("rate", 0.0),
            }
        )
        chart_comparison.append(
            {
                "id": m.id,
                "name": m.name,
                "children": m_stat.get("children", 0),
                "present": m_stat.get("present", 0),
                "rate": m_stat.get("rate", 0.0),
            }
        )
        breakdown_rows.append(
            {
                "branch": m.branch.name if m.branch else (user.branch.name if user.branch else "Branch"),
                "city": m.branch.city if m.branch else (user.branch.city if user.branch else "—"),
                "mandal": m.name,
                "sanchalak": m.sanchalak.full_name if m.sanchalak else "—",
                "children": m_stat.get("children", 0),
                "present": m_stat.get("present", 0),
                "slot_present": m_stat.get("slot_present", 0),
                "sessions": m_stat.get("sessions", 0),
                "avg_present": m_stat.get("avg_present", 0.0),
                "rate": m_stat.get("rate", 0.0),
            }
        )

    return {
        "year_val": year_val,
        "month_val": month_val,
        "week_val": week_val,
        "m_id": m_id,
        "report_type": report_type,
        "mandals": mandals,
        "active_bm_ids": active_bm_ids,
        "metrics": metrics,
        "comparison": comparison,
        "chart_comparison": chart_comparison,
        "breakdown_rows": breakdown_rows,
    }


@router.get("/reports")
def reports(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    type: str | None = None,
    year: str | None = None,
    month: str | None = None,
    week: str | None = None,
    mandal_id: str | None = None,
):
    data = _collect_branch_report_data(request, user, db, type, year, month, week, mandal_id)
    metrics = data["metrics"]

    return templates.TemplateResponse(
        "branch_admin/reports.html",
        _ctx(
            request,
            user,
            active="reports",
            year=data["year_val"],
            month=data["month_val"],
            week_filter=data["week_val"],
            report_type=data["report_type"],
            month_label=f"{gujarati_month(data['month_val'])} {data['year_val']}",
            total_children=metrics["total_children"],
            kpi_present=metrics["present"],
            kpi_absent=metrics["absent"],
            kpi_rate=metrics["rate"],
            active_sessions=metrics["active_sessions"],
            unique_present=metrics["unique_present"],
            week_rows=metrics["week_rows"],
            comparison=data["comparison"],
            chart_comparison=data["chart_comparison"],
            mandals=data["mandals"],
            selected_mandal=data["m_id"],
        ),
    )


@router.get("/reports/export.xlsx")
def reports_export_xlsx(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    type: str | None = None,
    year: str | None = None,
    month: str | None = None,
    week: str | None = None,
    mandal_id: str | None = None,
):
    data = _collect_branch_report_data(request, user, db, type, year, month, week, mandal_id)
    branch_name = user.branch.name if user.branch else "Branch"
    scope = branch_name
    if data["m_id"] and data["breakdown_rows"]:
        scope = f"{branch_name} — {data['breakdown_rows'][0]['mandal']}"
    xlsx_bytes = build_attendance_report_xlsx(
        db,
        scope_label=scope,
        scoped_mandal_ids=data["active_bm_ids"],
        year_val=data["year_val"],
        month_val=data["month_val"],
        week_val=data["week_val"],
        metrics=data["metrics"],
        breakdown_rows=data["breakdown_rows"],
    )
    fname = f"branch_attendance_report_{gujarati_month(data['month_val'])}_{data['year_val']}.xlsx"
    return xlsx_download_response(xlsx_bytes, fname)


@router.get("/reports/summary")
def reports_summary(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    months: str | None = None,
    mandal_id: str | None = None,
    q: str | None = None,
):
    m_count = safe_int(months) or 3
    m_count = max(1, min(m_count, 24))
    m_id = safe_int(mandal_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).order_by(BalMandal.name).all()
    bm_ids = [m.id for m in mandals]
    active_bm_ids = [m_id] if m_id and m_id in bm_ids else bm_ids
    summary = compute_multi_month_summary(db, active_bm_ids, months=m_count, search_q=q or "")
    return templates.TemplateResponse(
        "reports/multi_month_summary.html",
        _ctx(
            request,
            user,
            active="reports",
            base_url="/branch-admin/reports/summary",
            back_url="/branch-admin/reports",
            branches=[],
            mandals=mandals,
            selected_branch=None,
            selected_mandal=m_id,
            search_q=q or "",
            **summary,
        ),
    )


@router.get("/reports/summary/export.xlsx")
def reports_summary_export_xlsx(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    months: str | None = None,
    mandal_id: str | None = None,
    q: str | None = None,
):
    m_count = max(1, min(safe_int(months) or 3, 24))
    m_id = safe_int(mandal_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).order_by(BalMandal.name).all()
    bm_ids = [m.id for m in mandals]
    active_bm_ids = [m_id] if m_id and m_id in bm_ids else bm_ids
    summary = compute_multi_month_summary(db, active_bm_ids, months=m_count, search_q=q or "")
    scope = user.branch.name if user.branch else "Branch"
    if m_id:
        bm = db.get(BalMandal, m_id)
        if bm:
            scope = f"{scope} — {bm.name}"
    xlsx_bytes = build_multi_month_report_xlsx(
        db,
        scope_label=scope,
        scoped_mandal_ids=active_bm_ids,
        summary=summary,
        search_q=q or "",
    )
    return xlsx_download_response(xlsx_bytes, f"branch_attendance_summary_{m_count}_months.xlsx")


@router.get("/bus-routes")
def bus_routes_list(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    msg: str | None = None,
):
    routes = db.query(BusRoute).filter(BusRoute.branch_id == user.branch_id).order_by(BusRoute.name).all()
    mandal_ids = [m.id for m in db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()]
    route_counts: dict[str, int] = {}
    if mandal_ids:
        children_on_bus = (
            db.query(Child.bus_route, func.count(Child.id))
            .filter(Child.bal_mandal_id.in_(mandal_ids), Child.uses_bus.is_(True), Child.is_active.is_(True))
            .group_by(Child.bus_route)
            .all()
        )
        route_counts = {r_name: cnt for r_name, cnt in children_on_bus if r_name}
    branch_name = user.branch.name if user.branch else "your branch"
    return templates.TemplateResponse(
        "bus_routes/index.html",
        _ctx(
            request,
            user,
            active="bus_routes",
            routes=routes,
            route_counts=route_counts,
            msg=msg,
            role_base="/branch-admin",
            enroll_url="/branch-admin/children/add",
            scope_title=user.branch.name if user.branch else "Branch Admin",
            scope_name=branch_name,
        ),
    )


@router.post("/bus-routes/add")
def bus_route_add(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    name: str = Form(...),
):
    clean_name = name.strip()
    if not clean_name:
        return RedirectResponse("/branch-admin/bus-routes?msg=empty", status_code=303)
    existing = (
        db.query(BusRoute)
        .filter(BusRoute.branch_id == user.branch_id, func.lower(BusRoute.name) == clean_name.lower())
        .first()
    )
    if existing:
        return RedirectResponse("/branch-admin/bus-routes?msg=exists", status_code=303)
    db.add(BusRoute(name=clean_name[:100], branch_id=user.branch_id))
    db.commit()
    return RedirectResponse("/branch-admin/bus-routes?msg=added", status_code=303)


@router.post("/bus-routes/{route_id}/delete")
def bus_route_delete(
    route_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    br = db.get(BusRoute, route_id)
    if br and br.branch_id == user.branch_id:
        db.delete(br)
        db.commit()
    return RedirectResponse("/branch-admin/bus-routes?msg=deleted", status_code=303)


# --- DELETE ENDPOINTS FOR BRANCH ADMIN ---

@router.post("/bal-mandals/{mandal_id}/delete")
def bal_mandal_delete(
    mandal_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    mandal = db.get(BalMandal, mandal_id)
    if mandal and mandal.branch_id == user.branch_id:
        db.query(Attendance).filter(Attendance.bal_mandal_id == mandal.id).delete()
        for c in db.query(Child).filter(Child.bal_mandal_id == mandal.id).all():
            if c.face_photo:
                p = UPLOAD_DIR / c.face_photo
                if p.exists() and p.is_file():
                    try:
                        p.unlink()
                    except Exception:
                        pass
            db.delete(c)
        db.query(User).filter(User.bal_mandal_id == mandal.id).update({"bal_mandal_id": None})
        db.delete(mandal)
        db.commit()
    return RedirectResponse("/branch-admin/bal-mandals", status_code=303)


@router.post("/sanchalaks/{user_id}/delete")
def sanchalak_delete(
    user_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if target and target.branch_id == user.branch_id and target.role == "sanchalak":
        target.bal_mandal_id = None
        target.branch_id = None
        db.delete(target)
        db.commit()
    return RedirectResponse("/branch-admin/sanchalaks", status_code=303)


@router.post("/children/{child_id}/delete")
@router.post("/children/{child_id}/deactivate")
def child_deactivate(
    child_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    child = db.get(Child, child_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]
    if child and child.bal_mandal_id in bm_ids:
        # REQUIREMENT: History must not be deleted!
        # Soft-deactivate child. NEVER delete Attendance records.
        child.is_active = False
        db.commit()
    return RedirectResponse("/branch-admin/children?archived=1", status_code=303)


@router.post("/children/{child_id}/reactivate")
def child_reactivate(
    child_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
):
    child = db.get(Child, child_id)
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).all()
    bm_ids = [m.id for m in mandals]
    if child and child.bal_mandal_id in bm_ids:
        child.is_active = True
        db.commit()
    return RedirectResponse("/branch-admin/children?reactivated=1", status_code=303)


# --- EVENTS & SCHEDULES MANAGEMENT ---
@router.get("/events")
def events_list(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    mandal_id: str | None = None,
    filter_type: str | None = None,
):
    m_id = safe_int(mandal_id)
    today = ist_today()
    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).order_by(BalMandal.name).all()
    branch_bm_ids = [m.id for m in mandals]
    query = (
        db.query(Event)
        .options(joinedload(Event.bal_mandal), joinedload(Event.creator))
        .filter(
            Event.is_active.is_(True),
            visible_events_filter(user, branch_bm_ids=branch_bm_ids),
        )
    )
    if m_id:
        query = query.filter(Event.bal_mandal_id == m_id)

    if filter_type == "past":
        query = query.filter(Event.event_date < today).order_by(Event.event_date.desc(), Event.event_time.desc())
    elif filter_type == "all":
        query = query.order_by(Event.event_date.desc(), Event.event_time.desc())
    else:
        query = query.filter(Event.event_date >= today).order_by(Event.event_date.asc(), Event.event_time.asc())

    events = query.all()

    return templates.TemplateResponse(
        "branch_admin/events.html",
        _ctx(
            request,
            user,
            active="events",
            events=events,
            mandals=mandals,
            selected_mandal=m_id,
            filter_type=filter_type or "upcoming",
            today=today,
        ),
    )


@router.post("/events/add")
def event_add(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    title: str = Form(...),
    event_date: str = Form(...),
    event_time: str = Form(""),
    event_end_time: str = Form(""),
    attendance_start_time: str = Form(""),
    attendance_end_time: str = Form(""),
    event_type: str = Form("Special Sabha"),
    bal_mandal_id: str | None = Form(None),
    location: str = Form(""),
    description: str = Form(""),
    next_url: str = Form("/branch-admin/events"),
):
    try:
        e_date = date.fromisoformat(event_date.strip())
    except (ValueError, TypeError):
        e_date = ist_today()

    m_id = safe_int(bal_mandal_id) if bal_mandal_id and bal_mandal_id != "all" else None
    a_start = attendance_start_time.strip() if attendance_start_time else (event_time.strip() if event_time else "")
    a_end = attendance_end_time.strip() if attendance_end_time else ""

    new_event = Event(
        title=title.strip(),
        description=description.strip() if description else "",
        event_date=e_date,
        event_time=event_time.strip() if event_time else "",
        event_end_time=event_end_time.strip() if event_end_time else "",
        attendance_start_time=a_start,
        attendance_end_time=a_end,
        event_type=event_type.strip() if event_type else "Special Sabha",
        location=location.strip() if location else "",
        branch_id=user.branch_id,
        bal_mandal_id=m_id,
        target_role="all",
        created_by_id=user.id,
        is_active=True,
    )
    db.add(new_event)
    db.commit()
    try:
        from .notifications import create_event_notification
        create_event_notification(db, new_event, user)
    except Exception as e:
        print("Notification dispatch error:", e)
    redirect_to = next_url if next_url and next_url.startswith("/") else "/branch-admin/events"
    sep = "&" if "?" in redirect_to else "?"
    return RedirectResponse(f"{redirect_to}{sep}event_created=1", status_code=303)


@router.post("/events/{event_id}/delete")
def event_delete(
    event_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    next_url: str = Form("/branch-admin/events"),
):
    evt = db.get(Event, event_id)
    if evt and (evt.created_by_id == user.id or evt.branch_id == user.branch_id):
        db.delete(evt)
        db.commit()
    redirect_to = next_url if next_url and next_url.startswith("/") else "/branch-admin/events"
    sep = "&" if "?" in redirect_to else "?"
    return RedirectResponse(f"{redirect_to}{sep}event_deleted=1", status_code=303)


@router.post("/events/{event_id}/complete")
def event_complete(
    event_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    next_url: str = Form("/branch-admin/dashboard"),
):
    evt = db.get(Event, event_id)
    redirect_to = next_url if next_url and next_url.startswith("/") else "/branch-admin/dashboard"
    sep = "&" if "?" in redirect_to else "?"
    if evt:
        # Strictly enforce: Only the person who added this event can mark it as completed
        if evt.created_by_id != user.id:
            return RedirectResponse(f"{redirect_to}{sep}error=unauthorized_event_completion", status_code=303)
        evt.is_completed = True
        evt.completed_at = ist_now()
        evt.completed_by_id = user.id
        db.commit()
    return RedirectResponse(f"{redirect_to}{sep}event_completed=1", status_code=303)


@router.post("/events/{event_id}/uncomplete")
def event_uncomplete(
    event_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    next_url: str = Form("/branch-admin/dashboard"),
):
    evt = db.get(Event, event_id)
    redirect_to = next_url if next_url and next_url.startswith("/") else "/branch-admin/dashboard"
    sep = "&" if "?" in redirect_to else "?"
    if evt:
        # Strictly enforce: Only the person who added this event can reopen it
        if evt.created_by_id != user.id:
            return RedirectResponse(f"{redirect_to}{sep}error=unauthorized_event_completion", status_code=303)
        evt.is_completed = False
        evt.completed_at = None
        db.commit()
    return RedirectResponse(f"{redirect_to}{sep}event_reopened=1", status_code=303)


@router.get("/events/{event_id}/attendance")
def event_attendance_view(
    event_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    mandal_id: str | None = None,
):
    evt = (
        db.query(Event)
        .options(joinedload(Event.creator), joinedload(Event.branch), joinedload(Event.bal_mandal))
        .filter(Event.id == event_id)
        .first()
    )
    if not evt or not user_can_view_event_report(user, evt):
        return RedirectResponse("/branch-admin/events?error=unauthorized_event", status_code=303)

    mandals = db.query(BalMandal).filter(BalMandal.branch_id == user.branch_id).order_by(BalMandal.name).all()
    branch_bm_ids = [m.id for m in mandals]
    scope_bm_ids = [evt.bal_mandal_id] if (evt.bal_mandal_id and evt.bal_mandal_id in branch_bm_ids) else branch_bm_ids

    req_mandal_id = safe_int(mandal_id)
    if mandal_id == "all":
        selected_mandal = "all"
        filter_bm_ids = branch_bm_ids
    elif req_mandal_id and req_mandal_id in branch_bm_ids:
        selected_mandal = req_mandal_id
        filter_bm_ids = [req_mandal_id]
    elif evt.bal_mandal_id and evt.bal_mandal_id in branch_bm_ids:
        selected_mandal = evt.bal_mandal_id
        filter_bm_ids = [evt.bal_mandal_id]
    else:
        selected_mandal = "all"
        filter_bm_ids = branch_bm_ids

    report = build_event_attendance_report(db, evt, scope_bm_ids=scope_bm_ids, filter_bm_ids=filter_bm_ids)

    return templates.TemplateResponse(
        "branch_admin/event_attendance.html",
        _ctx(
            request,
            user,
            active="events",
            event=evt,
            mandals=mandals,
            selected_mandal=selected_mandal,
            records=report["records"],
            total_event_present=report["total_event_present"],
            total_children=report["total_children"],
        ),
    )


@router.post("/events/{event_id}/attendance")
async def event_attendance_submit(
    event_id: int,
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    bal_mandal_id: int = Form(...),
):
    evt = db.get(Event, event_id)
    if not evt:
        return RedirectResponse("/branch-admin/dashboard", status_code=303)

    form_data = await request.form()
    submitted_child_ids = set()
    for key, val in form_data.multi_items():
        if key == "child_ids":
            try:
                submitted_child_ids.add(int(val))
            except (ValueError, TypeError):
                pass

    all_children = (
        db.query(Child)
        .filter(Child.bal_mandal_id == bal_mandal_id, Child.is_active.is_(True))
        .all()
    )

    target_date = evt.event_date
    w_num = week_number_for(target_date)

    for child in all_children:
        existing = (
            db.query(Attendance)
            .filter(Attendance.child_id == child.id, Attendance.event_id == evt.id)
            .first()
        )
        if child.id in submitted_child_ids:
            if existing:
                existing.status = "present"
                existing.marked_by = user.id
            else:
                att = Attendance(
                    child_id=child.id,
                    bal_mandal_id=bal_mandal_id,
                    attendance_date=target_date,
                    year=target_date.year,
                    month=target_date.month,
                    week_number=w_num,
                    status="present",
                    event_id=evt.id,
                    marked_by=user.id,
                )
                db.add(att)
        else:
            if existing:
                db.delete(existing)

    db.commit()
    return RedirectResponse(f"/branch-admin/events/{event_id}/attendance?mandal_id={bal_mandal_id}&saved=1", status_code=303)




