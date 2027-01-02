from __future__ import annotations
import base64
import uuid
from datetime import date

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session, joinedload

from ..auth import ROLE_HOME, hash_password
from ..database import get_db, UPLOAD_DIR
from ..deps import role_required, safe_int
from ..excel_utils import (
    build_attendance_report_xlsx,
    build_multi_month_report_xlsx,
    xlsx_download_response,
)
from ..models import Attendance, BalMandal, Branch, BusRoute, Child, Event, User
from ..report_utils import (
    build_event_attendance_report,
    compute_monthly_report_metrics,
    compute_multi_month_summary,
    count_distinct_present_children,
)
from ..settings_utils import format_cooldown_label, get_scan_cooldown_minutes, set_scan_cooldown_minutes
from ..weeks import current_week_info, format_dt, gujarati_month, ist_now, ist_today
from ..child_utils import (
    STANDARDS,
    apply_child_filters,
    build_child_filter_options,
    parse_dob_strict,
    promote_standard,
    save_normalized_face_photo,
    validate_child_form_data,
)

router = APIRouter(prefix="/super-admin", tags=["super-admin"])
templates: Jinja2Templates | None = None

CITIES = [
    "Ahmedabad",
    "Amreli",
    "Anand",
    "Ankleshwar",
    "Bardoli",
    "Bengaluru",
    "Bharuch",
    "Bhavnagar",
    "Bhuj",
    "Bilimora",
    "Botad",
    "Chennai",
    "Dahod",
    "Deesa",
    "Delhi",
    "Dwarka",
    "Gandhidham",
    "Gandhinagar",
    "Godhra",
    "Gondal",
    "Himmatnagar",
    "Hyderabad",
    "Indore",
    "Jaipur",
    "Jamnagar",
    "Jetpur",
    "Junagadh",
    "Kalol",
    "Keshod",
    "Khambhat",
    "Kolkata",
    "Kutch",
    "Mahesana",
    "Modasa",
    "Morbi",
    "Mumbai",
    "Nadiad",
    "Navsari",
    "Palanpur",
    "Patan",
    "Porbandar",
    "Pune",
    "Rajkot",
    "Rajpipla",
    "Surat",
    "Surendranagar",
    "Unjha",
    "Vadodara",
    "Valsad",
    "Vapi",
    "Veraval",
    "Visnagar",
]


def _all_cities(db: Session) -> list[str]:
    db_cities = {
        row[0].strip()
        for row in db.query(Branch.city).distinct().all()
        if row[0] and row[0].strip()
    }
    return sorted(set(CITIES) | db_cities)


def _save_data_url(data_url: str, prefix: str = "scan") -> str | None:
    return save_normalized_face_photo(data_url, prefix)


def _ctx(request: Request, user: User, **extra):
    return {
        "request": request,
        "user": user,
        "active": extra.pop("active", "dashboard"),
        "week": current_week_info(),
        **extra,
    }


@router.get("/")
@router.get("/dashboard")
def dashboard(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    branches = db.query(Branch).order_by(Branch.name).all()
    total_branches = len(branches)
    total_bm = db.query(BalMandal).count()
    total_children = db.query(Child).filter(Child.is_active.is_(True)).count()
    total_admins = db.query(User).filter(User.role == "branch_admin").count()
    total_sanchalaks = db.query(User).filter(User.role == "sanchalak").count()

    week = current_week_info()
    today_present = (
        db.query(func.count(Attendance.id))
        .filter(Attendance.attendance_date == week["date"])
        .scalar()
        or 0
    )
    recent_scans = (
        db.query(Attendance)
        .options(
            joinedload(Attendance.child),
            joinedload(Attendance.bal_mandal).joinedload(BalMandal.branch),
        )
        .order_by(Attendance.scanned_at.desc())
        .limit(10)
        .all()
    )
    present = count_distinct_present_children(db, week["year"], week["month"], week["week_number"])
    rate = min(100.0, round((present / total_children) * 100, 1)) if total_children else 0

    branch_rows = []
    for b in branches:
        admin = (
            db.query(User)
            .filter(User.branch_id == b.id, User.role == "branch_admin")
            .first()
        )
        bm_ids = [m.id for m in b.bal_mandals]
        kids = db.query(Child).filter(Child.bal_mandal_id.in_(bm_ids), Child.is_active.is_(True)).count() if bm_ids else 0
        present_b = count_distinct_present_children(db, week["year"], week["month"], week["week_number"], bm_ids) if bm_ids else 0

        mandals_detail = []
        for m in b.bal_mandals:
            m_kids = db.query(Child).filter(Child.bal_mandal_id == m.id, Child.is_active.is_(True)).count()
            m_pres = count_distinct_present_children(db, week["year"], week["month"], week["week_number"], [m.id])
            sanch = (
                db.query(User)
                .filter(User.bal_mandal_id == m.id, User.role == "sanchalak")
                .first()
            )
            mandals_detail.append({
                "id": m.id,
                "name": m.name,
                "weekday": m.weekday,
                "meeting_time": m.meeting_time,
                "sanchalak_name": sanch.full_name if sanch else "—",
                "sanchalak_mobile": sanch.mobile if sanch else None,
                "children_count": m_kids,
                "present_count": m_pres,
                "rate": min(round((m_pres / m_kids) * 100, 1), 100.0) if m_kids else 0,
            })

        branch_rows.append(
            {
                "branch": b,
                "admin": admin,
                "mandals": len(bm_ids),
                "mandals_detail": mandals_detail,
                "children": kids,
                "present": present_b,
                "absent": max(kids - present_b, 0),
                "rate": min(round((present_b / kids) * 100, 1), 100.0) if kids else 0,
            }
        )
    branch_rows.sort(key=lambda r: r["rate"], reverse=True)

    top_mandals = []
    for br in branch_rows:
        b_obj = br["branch"]
        for md in br["mandals_detail"]:
            top_mandals.append({
                **md,
                "branch_id": b_obj.id,
                "branch_name": b_obj.name,
                "branch_city": b_obj.city,
            })
    top_mandals.sort(
        key=lambda m: (m["rate"], m["present_count"], m["children_count"]),
        reverse=True,
    )

    week_stats = []
    for w in range(1, 6):
        p = count_distinct_present_children(db, week["year"], week["month"], w)
        week_stats.append({"week": w, "present": p, "rate": min(100, round((p / total_children) * 100)) if total_children else 0})

    try:
        upcoming_events = (
            db.query(Event)
            .options(joinedload(Event.branch), joinedload(Event.bal_mandal), joinedload(Event.creator))
            .filter(
                Event.is_active.is_(True),
                Event.is_completed.is_(False),
                Event.event_date >= ist_today(),
            )
            .order_by(Event.event_date.asc(), Event.event_time.asc())
            .limit(6)
            .all()
        )
    except Exception as e:
        print("Super admin upcoming events query warning:", e)
        db.rollback()
        upcoming_events = []

    all_mandals = db.query(BalMandal).order_by(BalMandal.name).all()

    try:
        featured_event = (
            db.query(Event)
            .options(joinedload(Event.creator), joinedload(Event.branch), joinedload(Event.bal_mandal))
            .filter(
                Event.is_active.is_(True),
                Event.is_completed.is_(False),
                Event.event_date >= ist_today(),
            )
            .order_by(Event.event_date.asc(), Event.event_time.asc())
            .first()
        )
    except Exception as e:
        print("Super admin featured event query warning:", e)
        db.rollback()
        featured_event = None

    featured_event_stats = None
    if featured_event:
        try:
            evt_present_count = (
                db.query(func.count(Attendance.id))
                .filter(
                    Attendance.event_id == featured_event.id,
                    Attendance.status == "present",
                )
                .scalar()
                or 0
            )
            featured_event_stats = {
                "present_count": evt_present_count,
                "total_children": total_children,
                "rate": min(round((evt_present_count / total_children) * 100, 1), 100.0) if total_children else 0,
            }
        except Exception as e:
            print("Super admin featured event stats query warning:", e)
            db.rollback()
            featured_event_stats = None

    cooldown_minutes = get_scan_cooldown_minutes(db)
    cooldown_label = format_cooldown_label(cooldown_minutes)

    return templates.TemplateResponse(
        "super_admin/dashboard.html",
        _ctx(
            request,
            user,
            active="dashboard",
            total_branches=total_branches,
            total_bm=total_bm,
            total_children=total_children,
            total_admins=total_admins,
            total_sanchalaks=total_sanchalaks,
            today_present=today_present,
            recent_scans=recent_scans,
            rate=rate,
            branch_rows=branch_rows,
            top_mandals=top_mandals,
            week_stats=week_stats,
            upcoming_events=upcoming_events,
            featured_event=featured_event,
            featured_event_stats=featured_event_stats,
            branches=branches,
            all_mandals=all_mandals,
            cooldown_minutes=cooldown_minutes,
            cooldown_label=cooldown_label,
        ),
    )


@router.get("/branches")
def branches_list(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    city: str | None = None,
):
    selected_city = (city or "").strip()
    branches_q = db.query(Branch).options(joinedload(Branch.bal_mandals))
    if selected_city:
        branches_q = branches_q.filter(Branch.city == selected_city)
    branches = branches_q.order_by(Branch.name).all()
    cities = sorted({
        row[0].strip()
        for row in db.query(Branch.city).distinct().all()
        if row[0] and row[0].strip()
    })
    week = current_week_info()
    rows = []
    for b in branches:
        admin = (
            db.query(User)
            .filter(User.branch_id == b.id, User.role == "branch_admin")
            .first()
        ) or (
            db.query(User)
            .filter(User.branch_id == b.id)
            .first()
        )
        bm_ids = [m.id for m in b.bal_mandals]
        kids = (
            db.query(func.count(Child.id))
            .join(BalMandal)
            .filter(BalMandal.branch_id == b.id, Child.is_active.is_(True))
            .scalar()
            or 0
        )
        present_b = (
            db.query(func.count(Attendance.id))
            .filter(
                Attendance.bal_mandal_id.in_(bm_ids),
                Attendance.year == week["year"],
                Attendance.month == week["month"],
                Attendance.week_number == week["week_number"],
            )
            .scalar()
            if bm_ids
            else 0
        ) or 0
        mandals_detail = []
        for m in b.bal_mandals:
            m_kids = db.query(Child).filter(Child.bal_mandal_id == m.id, Child.is_active.is_(True)).count()
            sanch = (
                db.query(User)
                .filter(User.bal_mandal_id == m.id, User.role == "sanchalak")
                .first()
            )
            mandals_detail.append({
                "id": m.id,
                "name": m.name,
                "weekday": m.weekday,
                "sanchalak_name": sanch.full_name if sanch else "—",
                "children_count": m_kids,
            })
        rows.append({
            "branch": b,
            "admin": admin,
            "children": kids,
            "present": present_b,
            "rate": round((present_b / kids) * 100, 1) if kids else 0,
            "mandals_detail": mandals_detail,
        })
    return templates.TemplateResponse(
        "super_admin/branches.html",
        _ctx(request, user, active="branches", rows=rows, cities=cities, selected_city=selected_city),
    )


@router.get("/branches/{branch_id}/summary")
def branch_summary_view(
    branch_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    branch = db.get(Branch, branch_id)
    if not branch:
        return RedirectResponse("/super-admin/branches", status_code=303)

    admin = (
        db.query(User)
        .filter(User.branch_id == branch_id, User.role == "branch_admin")
        .first()
    ) or (
        db.query(User)
        .filter(User.branch_id == branch_id)
        .first()
    )
    week = current_week_info()
    bm_ids = [m.id for m in branch.bal_mandals]
    kids = db.query(Child).filter(Child.bal_mandal_id.in_(bm_ids), Child.is_active.is_(True)).count() if bm_ids else 0
    present_b = (
        db.query(func.count(Attendance.id))
        .filter(
            Attendance.bal_mandal_id.in_(bm_ids),
            Attendance.year == week["year"],
            Attendance.month == week["month"],
            Attendance.week_number == week["week_number"],
        )
        .scalar()
        if bm_ids
        else 0
    ) or 0
    rate = min(round((present_b / kids) * 100, 1), 100.0) if kids else 0

    mandals_detail = []
    for m in branch.bal_mandals:
        m_kids = db.query(Child).filter(Child.bal_mandal_id == m.id, Child.is_active.is_(True)).count()
        m_pres = (
            db.query(func.count(Attendance.id))
            .filter(
                Attendance.bal_mandal_id == m.id,
                Attendance.year == week["year"],
                Attendance.month == week["month"],
                Attendance.week_number == week["week_number"],
            )
            .scalar()
            or 0
        )
        sanch = (
            db.query(User)
            .filter(User.bal_mandal_id == m.id, User.role == "sanchalak")
            .first()
        )
        mandals_detail.append({
            "id": m.id,
            "name": m.name,
            "weekday": m.weekday,
            "meeting_time": m.meeting_time,
            "sanchalak_name": sanch.full_name if sanch else "—",
            "sanchalak_mobile": sanch.mobile if sanch else None,
            "children_count": m_kids,
            "present_count": m_pres,
            "absent_count": max(m_kids - m_pres, 0),
            "rate": min(round((m_pres / m_kids) * 100, 1), 100.0) if m_kids else 0,
        })

    # Weekly attendance trends for this branch
    week_stats = []
    for w in range(1, 6):
        p = (
            db.query(func.count(Attendance.id))
            .filter(
                Attendance.bal_mandal_id.in_(bm_ids),
                Attendance.year == week["year"],
                Attendance.month == week["month"],
                Attendance.week_number == w,
            )
            .scalar()
            if bm_ids
            else 0
        ) or 0
        week_stats.append({"week": w, "present": p, "rate": min(round((p / kids) * 100), 100) if kids else 0})

    return templates.TemplateResponse(
        "super_admin/branch_summary.html",
        _ctx(
            request,
            user,
            active="branches",
            branch=branch,
            admin=admin,
            mandals=mandals_detail,
            total_mandals=len(bm_ids),
            total_children=kids,
            present=present_b,
            absent=max(kids - present_b, 0),
            rate=rate,
            week_stats=week_stats,
        ),
    )


@router.get("/branches/add")
def branch_add_form(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    return templates.TemplateResponse(
        "super_admin/branch_form.html",
        _ctx(request, user, active="branches", branch=None, admin=None, cities=_all_cities(db)),
    )


@router.post("/branches/add")
def branch_add(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    name: str = Form(...),
    code: str = Form(...),
    city: str = Form(...),
    custom_city: str = Form(""),
    phone: str = Form(""),
    address: str = Form(""),
    admin_name: str = Form(""),
    admin_mobile: str = Form(""),
    admin_username: str = Form(""),
    admin_role: str = Form("branch_admin"),
    admin_password: str = Form(""),
    status: str = Form("Active"),
):
    final_city = custom_city.strip() if city.strip() == "__other__" and custom_city.strip() else city.strip()
    branch = Branch(
        name=name.strip(),
        code=code.strip(),
        city=final_city or "Rajkot",
        phone=phone.strip() or None,
        address=address.strip() or None,
        is_active=status == "Active",
    )
    db.add(branch)
    db.flush()
    u_name = admin_username.strip()
    if not u_name and code.strip():
        clean_code = "".join(c for c in code.lower() if c.isalnum() or c == "_")
        u_name = f"admin_{clean_code}"

    if u_name:
        u_role = admin_role.strip() if admin_role.strip() in ["branch_admin", "sanchalak", "super_admin"] else "branch_admin"
        pwd = admin_password.strip() or "branch123"
        existing = db.query(User).filter(User.username == u_name).first()
        if existing:
            existing.branch_id = branch.id
            existing.role = u_role
            if admin_name.strip():
                existing.full_name = admin_name.strip()
            if admin_mobile.strip():
                existing.mobile = admin_mobile.strip()
            if admin_password.strip():
                existing.password_hash = hash_password(admin_password.strip())
                existing.plain_password = admin_password.strip()
        else:
            db.add(
                User(
                    username=u_name,
                    password_hash=hash_password(pwd),
                    plain_password=pwd,
                    full_name=admin_name.strip() or u_name,
                    mobile=admin_mobile.strip() or None,
                    role=u_role,
                    branch_id=branch.id,
                )
            )
    db.commit()
    return RedirectResponse("/super-admin/branches", status_code=303)


@router.get("/branches/{branch_id}/edit")
def branch_edit_form(
    branch_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    branch = db.get(Branch, branch_id)
    if not branch:
        return RedirectResponse("/super-admin/branches", status_code=303)
    admin = (
        db.query(User)
        .filter(User.branch_id == branch_id, User.role == "branch_admin")
        .first()
    ) or (
        db.query(User)
        .filter(User.branch_id == branch_id)
        .first()
    )
    return templates.TemplateResponse(
        "super_admin/branch_form.html",
        _ctx(request, user, active="branches", branch=branch, admin=admin, cities=_all_cities(db)),
    )


@router.post("/branches/{branch_id}/edit")
def branch_edit(
    branch_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    name: str = Form(...),
    code: str = Form(...),
    city: str = Form(...),
    custom_city: str = Form(""),
    phone: str = Form(""),
    address: str = Form(""),
    admin_name: str = Form(""),
    admin_mobile: str = Form(""),
    admin_username: str = Form(""),
    admin_role: str = Form("branch_admin"),
    admin_password: str = Form(""),
    status: str = Form("Active"),
):
    branch = db.get(Branch, branch_id)
    if not branch:
        return RedirectResponse("/super-admin/branches", status_code=303)
    final_city = custom_city.strip() if city.strip() == "__other__" and custom_city.strip() else city.strip()
    branch.name = name.strip()
    branch.code = code.strip()
    branch.city = final_city or branch.city
    branch.phone = phone.strip() or None
    branch.address = address.strip() or None
    branch.is_active = status == "Active"

    u_role = admin_role.strip() if admin_role.strip() in ["branch_admin", "sanchalak", "super_admin"] else "branch_admin"
    admin = (
        db.query(User)
        .filter(User.branch_id == branch_id, User.role == "branch_admin")
        .first()
    ) or (
        db.query(User)
        .filter(User.branch_id == branch_id)
        .first()
    )
    if admin:
        if admin_name.strip():
            admin.full_name = admin_name.strip()
        if admin_mobile.strip():
            admin.mobile = admin_mobile.strip()
        if admin_username.strip():
            admin.username = admin_username.strip()
        admin.role = u_role
        if admin_password.strip():
            admin.password_hash = hash_password(admin_password.strip())
            admin.plain_password = admin_password.strip()
    elif admin_username.strip():
        existing = db.query(User).filter(User.username == admin_username.strip()).first()
        if existing:
            existing.branch_id = branch.id
            existing.role = u_role
            if admin_name.strip():
                existing.full_name = admin_name.strip()
            if admin_mobile.strip():
                existing.mobile = admin_mobile.strip()
            if admin_password.strip():
                existing.password_hash = hash_password(admin_password.strip())
                existing.plain_password = admin_password.strip()
        else:
            pwd = admin_password.strip() or "branch123"
            db.add(
                User(
                    username=admin_username.strip(),
                    password_hash=hash_password(pwd),
                    plain_password=pwd,
                    full_name=admin_name.strip() or admin_username.strip(),
                    mobile=admin_mobile.strip() or None,
                    role=u_role,
                    branch_id=branch.id,
                )
            )
    db.commit()
    return RedirectResponse("/super-admin/branches", status_code=303)


@router.get("/reports")
def reports(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    type: str | None = None,
    year: str | None = None,
    month: str | None = None,
    week: str | None = None,
    branch_id: str | None = None,
    mandal_id: str | None = None,
):
    data = _collect_super_report_data(request, db, type, year, month, week, branch_id, mandal_id)
    all_branches = db.query(Branch).order_by(Branch.name).all()
    mandals_dropdown = (
        db.query(BalMandal).filter(BalMandal.branch_id == data["b_id"]).order_by(BalMandal.name).all()
        if data["b_id"]
        else db.query(BalMandal).order_by(BalMandal.name).all()
    )

    return templates.TemplateResponse(
        "super_admin/reports.html",
        _ctx(
            request,
            user,
            active="reports",
            year=data["year_val"],
            month=data["month_val"],
            week_filter=data["week_val"],
            report_type=data["report_type"],
            month_label=f"{gujarati_month(data['month_val'])} {data['year_val']}",
            total_children=data["metrics"]["total_children"],
            present=data["metrics"]["present"],
            absent=data["metrics"]["absent"],
            unique_present=data["metrics"]["unique_present"],
            active_sessions=data["metrics"]["active_sessions"],
            rate=data["metrics"]["rate"],
            week_rows=data["metrics"]["week_rows"],
            drill=data["drill"],
            branches=all_branches,
            mandals=mandals_dropdown,
            selected_branch=data["b_id"],
            selected_mandal=data["m_id"],
        ),
    )


def _collect_super_report_data(
    request: Request,
    db: Session,
    type: str | None,
    year: str | None,
    month: str | None,
    week: str | None,
    branch_id: str | None,
    mandal_id: str | None,
) -> dict:
    info = current_week_info()
    year_val = safe_int(year) or info["year"]
    month_val = safe_int(month) or info["month"]
    week_val = safe_int(week)
    b_id = safe_int(branch_id)
    m_id = safe_int(mandal_id)
    report_type = type or request.query_params.get("type") or ("weekly" if week_val else "monthly")

    if report_type in ("weekly", "week") and not week_val:
        week_val = info["week_number"] if month_val == info["month"] and year_val == info["year"] else 1

    branches_query = db.query(Branch).options(joinedload(Branch.bal_mandals)).order_by(Branch.name)
    if b_id:
        branches_query = branches_query.filter(Branch.id == b_id)
    branches_filtered = branches_query.all()

    scoped_mandal_ids = [
        m.id
        for b in branches_filtered
        for m in b.bal_mandals
        if not m_id or m.id == m_id
    ]
    metrics = compute_monthly_report_metrics(
        db,
        scoped_mandal_ids,
        year_val,
        month_val,
        week_filter=week_val,
    )

    drill = []
    for b in branches_filtered:
        for m in b.bal_mandals:
            if m_id and m.id != m_id:
                continue
            m_stat = metrics["mandal_metrics"].get(m.id, {})
            sanch = (
                db.query(User)
                .filter(User.bal_mandal_id == m.id, User.role == "sanchalak")
                .first()
            )
            drill.append(
                {
                    "branch_id": b.id,
                    "branch": b.name,
                    "branch_city": b.city,
                    "city": b.city,
                    "mandal": m.name,
                    "sanchalak": sanch.full_name if sanch else "—",
                    "children": m_stat.get("children", 0),
                    "present": m_stat.get("present", 0),
                    "slot_present": m_stat.get("slot_present", 0),
                    "slot_expected": m_stat.get("slot_expected", 0),
                    "sessions": m_stat.get("sessions", 0),
                    "avg_present": m_stat.get("avg_present", 0.0),
                    "rate": m_stat.get("rate", 0.0),
                }
            )
    return {
        "year_val": year_val,
        "month_val": month_val,
        "week_val": week_val,
        "b_id": b_id,
        "m_id": m_id,
        "report_type": report_type,
        "scoped_mandal_ids": scoped_mandal_ids,
        "metrics": metrics,
        "drill": drill,
        "branches_filtered": branches_filtered,
    }


@router.get("/reports/export.xlsx")
def reports_export_xlsx(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    type: str | None = None,
    year: str | None = None,
    month: str | None = None,
    week: str | None = None,
    branch_id: str | None = None,
    mandal_id: str | None = None,
):
    data = _collect_super_report_data(request, db, type, year, month, week, branch_id, mandal_id)
    scope_parts = ["All Branches"]
    if data["b_id"] and data["branches_filtered"]:
        scope_parts = [data["branches_filtered"][0].name]
    if data["m_id"] and data["drill"]:
        scope_parts.append(data["drill"][0]["mandal"])
    xlsx_bytes = build_attendance_report_xlsx(
        db,
        scope_label=" — ".join(scope_parts),
        scoped_mandal_ids=data["scoped_mandal_ids"],
        year_val=data["year_val"],
        month_val=data["month_val"],
        week_val=data["week_val"],
        metrics=data["metrics"],
        breakdown_rows=data["drill"],
    )
    fname = f"attendance_report_{gujarati_month(data['month_val'])}_{data['year_val']}.xlsx"
    return xlsx_download_response(xlsx_bytes, fname)


@router.get("/reports/summary")
def reports_summary(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    months: str | None = None,
    branch_id: str | None = None,
    mandal_id: str | None = None,
    q: str | None = None,
):
    m_count = safe_int(months) or 3
    m_count = max(1, min(m_count, 24))
    b_id = safe_int(branch_id)
    m_id = safe_int(mandal_id)

    mandals_q = db.query(BalMandal).filter(BalMandal.is_active.is_(True))
    if b_id:
        mandals_q = mandals_q.filter(BalMandal.branch_id == b_id)
    mandals_dropdown = mandals_q.order_by(BalMandal.name).all()

    if m_id:
        bm_ids = [m_id]
    elif b_id:
        bm_ids = [m.id for m in mandals_dropdown]
    else:
        bm_ids = [m.id for m in db.query(BalMandal).filter(BalMandal.is_active.is_(True)).all()]

    summary = compute_multi_month_summary(db, bm_ids, months=m_count, search_q=q or "")
    branches = db.query(Branch).order_by(Branch.name).all()
    return templates.TemplateResponse(
        "reports/multi_month_summary.html",
        _ctx(
            request,
            user,
            active="reports",
            base_url="/super-admin/reports/summary",
            back_url="/super-admin/reports",
            branches=branches,
            mandals=mandals_dropdown,
            selected_branch=b_id,
            selected_mandal=m_id,
            search_q=q or "",
            **summary,
        ),
    )


@router.get("/reports/summary/export.xlsx")
def reports_summary_export_xlsx(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    months: str | None = None,
    branch_id: str | None = None,
    mandal_id: str | None = None,
    q: str | None = None,
):
    m_count = max(1, min(safe_int(months) or 3, 24))
    b_id = safe_int(branch_id)
    m_id = safe_int(mandal_id)
    mandals_q = db.query(BalMandal).filter(BalMandal.is_active.is_(True))
    if b_id:
        mandals_q = mandals_q.filter(BalMandal.branch_id == b_id)
    mandals_dropdown = mandals_q.order_by(BalMandal.name).all()
    if m_id:
        bm_ids = [m_id]
    elif b_id:
        bm_ids = [m.id for m in mandals_dropdown]
    else:
        bm_ids = [m.id for m in db.query(BalMandal).filter(BalMandal.is_active.is_(True)).all()]

    summary = compute_multi_month_summary(db, bm_ids, months=m_count, search_q=q or "")
    scope = "All Branches"
    if b_id:
        br = db.get(Branch, b_id)
        scope = br.name if br else scope
    if m_id:
        bm = db.get(BalMandal, m_id)
        if bm:
            scope = f"{scope} — {bm.name}"
    xlsx_bytes = build_multi_month_report_xlsx(
        db,
        scope_label=scope,
        scoped_mandal_ids=bm_ids,
        summary=summary,
        search_q=q or "",
    )
    return xlsx_download_response(xlsx_bytes, f"attendance_summary_{m_count}_months.xlsx")


@router.get("/mandals")
def mandals_list(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    branch_id: str | None = None,
    mandal_id: str | None = None,
    q: str | None = None,
):
    b_id = safe_int(branch_id)
    m_id = safe_int(mandal_id)
    query = db.query(BalMandal).options(joinedload(BalMandal.branch), joinedload(BalMandal.sanchalak))
    if b_id:
        query = query.filter(BalMandal.branch_id == b_id)
    if m_id:
        query = query.filter(BalMandal.id == m_id)
    if q and q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(BalMandal.name.ilike(term))
    mandals = query.order_by(BalMandal.name).all()
    branches = db.query(Branch).order_by(Branch.name).all()
    all_mandals = (
        db.query(BalMandal).filter(BalMandal.branch_id == b_id).order_by(BalMandal.name).all()
        if b_id
        else db.query(BalMandal).order_by(BalMandal.name).all()
    )
    week = current_week_info()

    rows = []
    for m in mandals:
        kids = db.query(Child).filter(Child.bal_mandal_id == m.id, Child.is_active.is_(True)).count()
        pres = (
            db.query(func.count(Attendance.id))
            .filter(
                Attendance.bal_mandal_id == m.id,
                Attendance.year == week["year"],
                Attendance.month == week["month"],
                Attendance.week_number == week["week_number"],
            )
            .scalar()
            or 0
        )
        sanch = db.query(User).filter(User.bal_mandal_id == m.id, User.role == "sanchalak").first()
        rows.append({
            "mandal": m,
            "branch": m.branch,
            "sanchalak": sanch,
            "children": kids,
            "present": pres,
            "rate": min(round((pres / kids) * 100, 1), 100.0) if kids else 0,
        })
    return templates.TemplateResponse(
        "super_admin/mandals.html",
        _ctx(
            request,
            user,
            active="mandals",
            rows=rows,
            branches=branches,
            mandals=all_mandals,
            selected_branch=b_id,
            selected_mandal=m_id,
            search_query=q or "",
        ),
    )


@router.get("/users")
@router.get("/admin-panel")
def users_list(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    role: str | None = None,
    branch_id: str | None = None,
    mandal_id: str | None = None,
    q: str | None = None,
    msg: str | None = None,
):
    b_id = safe_int(branch_id)
    m_id = safe_int(mandal_id)
    role_val = role.strip() if role and role.strip() else None
    search_q = q.strip() if q and q.strip() else ""
    query = (
        db.query(User)
        .options(joinedload(User.branch), joinedload(User.bal_mandal))
        .filter(User.role.in_(["super_admin", "branch_admin", "sanchalak"]))
    )
    if role_val and role_val in ["super_admin", "branch_admin", "sanchalak"]:
        query = query.filter(User.role == role_val)
    if b_id:
        query = query.filter(User.branch_id == b_id)
    if m_id:
        query = query.filter(User.bal_mandal_id == m_id)
    if search_q:
        term = f"%{search_q}%"
        query = query.filter(
            (User.username.ilike(term)) | (User.full_name.ilike(term)) | (User.mobile.ilike(term))
        )

    users = query.order_by(
        case(
            (User.role == "super_admin", 1),
            (User.role == "branch_admin", 2),
            (User.role == "sanchalak", 3),
            else_=4,
        ),
        User.full_name,
    ).all()

    total_count = db.query(func.count(User.id)).scalar() or 0
    super_admin_count = db.query(func.count(User.id)).filter(User.role == "super_admin").scalar() or 0
    branch_admin_count = db.query(func.count(User.id)).filter(User.role == "branch_admin").scalar() or 0
    sanchalak_count = db.query(func.count(User.id)).filter(User.role == "sanchalak").scalar() or 0

    branches = db.query(Branch).order_by(Branch.name).all()
    mandals = (
        db.query(BalMandal).filter(BalMandal.branch_id == b_id).order_by(BalMandal.name).all()
        if b_id
        else db.query(BalMandal).order_by(BalMandal.name).all()
    )
    return templates.TemplateResponse(
        "super_admin/users.html",
        _ctx(
            request,
            user,
            active="users",
            users=users,
            branches=branches,
            mandals=mandals,
            selected_role=role_val,
            selected_branch=b_id,
            selected_mandal=m_id,
            q=search_q,
            msg=msg,
            total_count=total_count,
            super_admin_count=super_admin_count,
            branch_admin_count=branch_admin_count,
            sanchalak_count=sanchalak_count,
        ),
    )


@router.get("/users/{user_id}/impersonate")
def impersonate_user(
    user_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if not target or not target.is_active or target.role not in ("branch_admin", "sanchalak"):
        return RedirectResponse("/super-admin/users?msg=error_not_found", status_code=303)
    if not request.session.get("impersonator_id"):
        request.session["impersonator_id"] = user.id
    request.session["user_id"] = target.id
    request.session["role"] = target.role
    return RedirectResponse(ROLE_HOME.get(target.role, "/login"), status_code=303)


@router.get("/credentials")
def credentials_list():
    return RedirectResponse("/super-admin/users", status_code=303)


@router.post("/users/{user_id}/reset-password")
def reset_user_password(
    user_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    new_password: str = Form(...),
):
    target_user = db.get(User, user_id)
    if not target_user:
        return RedirectResponse("/super-admin/users?msg=error_not_found", status_code=303)
    pwd = new_password.strip()
    if pwd:
        target_user.password_hash = hash_password(pwd)
        target_user.plain_password = pwd
        db.commit()
    return RedirectResponse("/super-admin/users?msg=pwd_updated", status_code=303)


@router.get("/children")
def children_list(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    branch_id: str | None = None,
    mandal_id: str | None = None,
    status: str | None = None,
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
    city: str | None = None,
    leader: str | None = None,
    address: str | None = None,
    guardian: str | None = None,
):
    b_id = safe_int(branch_id)
    m_id = safe_int(mandal_id)
    query = (
        db.query(Child)
        .join(BalMandal)
        .join(Branch)
        .options(joinedload(Child.bal_mandal).joinedload(BalMandal.branch))
    )
    if status == "active":
        query = query.filter(Child.is_active.is_(True))
    elif status == "archived":
        query = query.filter(Child.is_active.is_(False))
    if b_id:
        query = query.filter(BalMandal.branch_id == b_id)
    if m_id:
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
        city=city,
        leader=leader,
        address=address,
        guardian=guardian,
    )
    children = query.order_by(Child.is_active.desc(), Child.name).all()

    branches = db.query(Branch).order_by(Branch.name).all()
    mandals = (
        db.query(BalMandal).filter(BalMandal.branch_id == b_id).order_by(BalMandal.name).all()
        if b_id
        else db.query(BalMandal).order_by(BalMandal.name).all()
    )
    filter_options = build_child_filter_options(db, branch_id=b_id)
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
        rows.append({
            "child": c,
            "mandal": c.bal_mandal,
            "branch": c.bal_mandal.branch if c.bal_mandal else None,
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
        "city": (city or "").strip(),
        "leader": (leader or "").strip(),
        "address": (address or "").strip(),
        "guardian": (guardian or "").strip(),
    }

    return templates.TemplateResponse(
        "super_admin/children.html",
        _ctx(
            request,
            user,
            active="children",
            rows=rows,
            branches=branches,
            mandals=mandals,
            selected_branch=b_id,
            selected_mandal=m_id,
            selected_status=status or "",
            search_query=q or "",
            filter_vals=filter_vals,
            filter_options=filter_options,
        ),
    )


@router.post("/children/promote-standards")
def promote_all_children_standards(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    children = db.query(Child).filter(Child.is_active.is_(True)).all()
    count = 0
    today = ist_today()
    for c in children:
        if c.standard:
            c.standard = promote_standard(c.standard)
            count += 1
        if c.dob:
            c.age = today.year - c.dob.year - ((today.month, today.day) < (c.dob.month, c.dob.day))
    db.commit()
    return RedirectResponse(f"/super-admin/children?promoted={count}", status_code=303)


@router.get("/attendance")
def attendance_scans(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    branch_id: str | None = None,
    mandal_id: str | None = None,
    scan_date: str | None = None,
):
    b_id = safe_int(branch_id)
    m_id = safe_int(mandal_id)
    query = (
        db.query(Attendance)
        .options(
            joinedload(Attendance.child),
            joinedload(Attendance.bal_mandal).joinedload(BalMandal.branch),
        )
    )
    if b_id:
        query = query.filter(Attendance.bal_mandal.has(BalMandal.branch_id == b_id))
    if m_id:
        query = query.filter(Attendance.bal_mandal_id == m_id)
    if scan_date and scan_date.strip():
        try:
            d = date.fromisoformat(scan_date.strip())
            query = query.filter(Attendance.attendance_date == d)
        except ValueError:
            pass

    scans = query.order_by(Attendance.scanned_at.desc()).limit(150).all()
    branches = db.query(Branch).order_by(Branch.name).all()
    mandals = (
        db.query(BalMandal).filter(BalMandal.branch_id == b_id).order_by(BalMandal.name).all()
        if b_id
        else db.query(BalMandal).order_by(BalMandal.name).all()
    )

    return templates.TemplateResponse(
        "super_admin/attendance.html",
        _ctx(
            request,
            user,
            active="attendance",
            scans=scans,
            branches=branches,
            mandals=mandals,
            selected_branch=b_id,
            selected_mandal=m_id,
            selected_date=scan_date or "",
        ),
    )


# --- DELETE ENDPOINTS FOR SUPER ADMIN ---

@router.post("/branches/{branch_id}/delete")
def branch_delete(
    branch_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    branch = db.get(Branch, branch_id)
    if branch:
        for m in branch.bal_mandals:
            db.query(Attendance).filter(Attendance.bal_mandal_id == m.id).delete()
            for c in db.query(Child).filter(Child.bal_mandal_id == m.id).all():
                if c.face_photo:
                    p = UPLOAD_DIR / c.face_photo
                    if p.exists() and p.is_file():
                        try:
                            p.unlink()
                        except Exception:
                            pass
                db.delete(c)
            db.query(User).filter(User.bal_mandal_id == m.id).update({"bal_mandal_id": None})
            db.delete(m)
        for u in db.query(User).filter(User.branch_id == branch.id).all():
            if u.role != "super_admin":
                db.delete(u)
            else:
                u.branch_id = None
        db.delete(branch)
        db.commit()
    return RedirectResponse("/super-admin/branches", status_code=303)


@router.post("/mandals/{mandal_id}/delete")
def mandal_delete(
    mandal_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    mandal = db.get(BalMandal, mandal_id)
    if mandal:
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
    return RedirectResponse("/super-admin/mandals", status_code=303)


@router.post("/users/{user_id}/delete")
def user_delete(
    user_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    if user_id != user.id:
        target = db.get(User, user_id)
        if target:
            target.bal_mandal_id = None
            target.branch_id = None
            db.delete(target)
            db.commit()
    return RedirectResponse("/super-admin/users", status_code=303)


@router.get("/children/{child_id}/edit")
def child_edit_form(
    child_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    child = db.get(Child, child_id)
    if not child:
        return RedirectResponse("/super-admin/children", status_code=303)
    mandals = db.query(BalMandal).options(joinedload(BalMandal.branch)).filter(BalMandal.is_active.is_(True)).order_by(BalMandal.name).all()
    bus_routes = db.query(BusRoute).options(joinedload(BusRoute.branch)).filter(BusRoute.is_active.is_(True)).order_by(BusRoute.name).all()
    leaders = db.query(User).filter(User.role.in_(["branch_admin", "sanchalak"]), User.is_active.is_(True)).order_by(User.full_name).all()
    return templates.TemplateResponse(
        "super_admin/child_form.html",
        _ctx(request, user, active="children", child=child, mandals=mandals, selected_mandal_id=child.bal_mandal_id, standards=STANDARDS, bus_routes=bus_routes, leaders=leaders),
    )


@router.post("/children/{child_id}/edit")
def child_edit_submit(
    child_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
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
    if not child:
        return RedirectResponse("/super-admin/children", status_code=303)
    m_id = safe_int(bal_mandal_id)
    mandals = db.query(BalMandal).options(joinedload(BalMandal.branch)).filter(BalMandal.is_active.is_(True)).order_by(BalMandal.name).all()
    bus_routes = db.query(BusRoute).options(joinedload(BusRoute.branch)).filter(BusRoute.is_active.is_(True)).order_by(BusRoute.name).all()
    leaders = db.query(User).filter(User.role.in_(["branch_admin", "sanchalak"]), User.is_active.is_(True)).order_by(User.full_name).all()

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
            "super_admin/child_form.html",
            _ctx(request, user, active="children", child=child, mandals=mandals, selected_mandal_id=m_id, standards=STANDARDS, bus_routes=bus_routes, leaders=leaders, form_data=form_data, error_msg=err),
        )

    # Check child_code uniqueness against other records
    existing = db.query(Child).filter(Child.child_code == child_code.strip(), Child.id != child.id).first()
    if existing:
        return templates.TemplateResponse(
            "super_admin/child_form.html",
            _ctx(request, user, active="children", child=child, mandals=mandals, selected_mandal_id=m_id, standards=STANDARDS, bus_routes=bus_routes, leaders=leaders, form_data=form_data, error_msg=f"Child ID '{child_code}' is already assigned to another child."),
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
    if m_id:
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
    return RedirectResponse("/super-admin/children?updated=1", status_code=303)


@router.post("/children/{child_id}/delete")
@router.post("/children/{child_id}/deactivate")
def child_deactivate(
    child_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    child = db.get(Child, child_id)
    if child:
        # REQUIREMENT: History must not be deleted!
        # Soft-deactivate child. NEVER delete Attendance records.
        child.is_active = False
        db.commit()
    return RedirectResponse("/super-admin/children?archived=1", status_code=303)


@router.post("/children/{child_id}/reactivate")
def child_reactivate(
    child_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    child = db.get(Child, child_id)
    if child:
        child.is_active = True
        db.commit()
    return RedirectResponse("/super-admin/children?reactivated=1", status_code=303)


@router.post("/attendance/{att_id}/delete")
def attendance_delete(
    att_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    att = db.get(Attendance, att_id)
    if att:
        if att.scan_photo:
            p = UPLOAD_DIR / att.scan_photo
            if p.exists() and p.is_file():
                try:
                    p.unlink()
                except Exception:
                    pass
        db.delete(att)
        db.commit()
    return RedirectResponse("/super-admin/attendance", status_code=303)


# --- EVENTS & SCHEDULES MANAGEMENT ---
@router.get("/events")
def events_list(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    branch_id: str | None = None,
    filter_type: str | None = None,
):
    b_id = safe_int(branch_id)
    query = db.query(Event).options(
        joinedload(Event.branch),
        joinedload(Event.bal_mandal),
        joinedload(Event.creator),
    ).filter(Event.is_active.is_(True))

    if b_id:
        query = query.filter(Event.branch_id == b_id)

    today = ist_today()
    if filter_type == "past":
        query = query.filter(Event.event_date < today).order_by(Event.event_date.desc(), Event.event_time.desc())
    elif filter_type == "all":
        query = query.order_by(Event.event_date.desc(), Event.event_time.desc())
    else:
        query = query.filter(Event.event_date >= today).order_by(Event.event_date.asc(), Event.event_time.asc())

    events = query.all()
    branches = db.query(Branch).order_by(Branch.name).all()
    mandals = db.query(BalMandal).order_by(BalMandal.name).all()

    return templates.TemplateResponse(
        "super_admin/events.html",
        _ctx(
            request,
            user,
            active="events",
            events=events,
            branches=branches,
            mandals=mandals,
            selected_branch=b_id,
            filter_type=filter_type or "upcoming",
            today=today,
        ),
    )


@router.post("/events/add")
def event_add(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    title: str = Form(...),
    event_date: str = Form(...),
    event_time: str = Form(""),
    event_end_time: str = Form(""),
    attendance_start_time: str = Form(""),
    attendance_end_time: str = Form(""),
    event_type: str = Form("Special Sabha"),
    branch_id: str | None = Form(None),
    bal_mandal_id: str | None = Form(None),
    target_role: str = Form("all"),
    location: str = Form(""),
    description: str = Form(""),
    next_url: str = Form("/super-admin/events"),
):
    try:
        e_date = date.fromisoformat(event_date.strip())
    except (ValueError, TypeError):
        e_date = ist_today()

    b_id = safe_int(branch_id) if branch_id and branch_id != "all" else None
    m_id = safe_int(bal_mandal_id) if bal_mandal_id and bal_mandal_id != "all" else None

    # Fallback to event_time if attendance_start_time is omitted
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
        branch_id=b_id,
        bal_mandal_id=m_id,
        target_role=target_role.strip() if target_role else "all",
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
    redirect_to = next_url if next_url and next_url.startswith("/") else "/super-admin/events"
    sep = "&" if "?" in redirect_to else "?"
    return RedirectResponse(f"{redirect_to}{sep}event_created=1", status_code=303)


@router.post("/events/{event_id}/delete")
def event_delete(
    event_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    next_url: str = Form("/super-admin/events"),
):
    evt = db.get(Event, event_id)
    if evt:
        db.delete(evt)
        db.commit()
    redirect_to = next_url if next_url and next_url.startswith("/") else "/super-admin/events"
    sep = "&" if "?" in redirect_to else "?"
    return RedirectResponse(f"{redirect_to}{sep}event_deleted=1", status_code=303)


@router.post("/users/quick-add")
def user_quick_add(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    role: str = Form(...),
    full_name: str = Form(...),
    username: str = Form(...),
    password: str = Form(...),
    mobile: str = Form(""),
    branch_id: str | None = Form(None),
    bal_mandal_id: str | None = Form(None),
    next_url: str = Form("/super-admin/users"),
):
    clean_username = username.strip().lower()
    clean_role = role.strip()
    if clean_role not in ["super_admin", "branch_admin", "sanchalak"]:
        clean_role = "branch_admin"

    existing = db.query(User).filter(User.username == clean_username).first()
    if existing:
        redirect_to = next_url if next_url and next_url.startswith("/") else "/super-admin/users"
        sep = "&" if "?" in redirect_to else "?"
        return RedirectResponse(f"{redirect_to}{sep}error=username_exists", status_code=303)

    b_id = safe_int(branch_id) if clean_role != "super_admin" else None
    m_id = safe_int(bal_mandal_id) if clean_role == "sanchalak" else None
    if clean_role == "sanchalak" and m_id:
        m = db.get(BalMandal, m_id)
        if m and not b_id:
            b_id = m.branch_id

    pwd = password.strip()
    new_user = User(
        username=clean_username,
        password_hash=hash_password(pwd),
        plain_password=pwd,
        full_name=full_name.strip() or clean_username,
        mobile=mobile.strip() if mobile else None,
        role=clean_role,
        branch_id=b_id,
        bal_mandal_id=m_id,
        is_active=True,
    )
    db.add(new_user)
    db.commit()
    redirect_to = next_url if next_url and next_url.startswith("/") else "/super-admin/users"
    sep = "&" if "?" in redirect_to else "?"
    return RedirectResponse(f"{redirect_to}{sep}user_created=1", status_code=303)


@router.post("/users/{user_id}/edit")
def user_edit(
    user_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    full_name: str = Form(...),
    username: str = Form(...),
    mobile: str = Form(""),
    role: str = Form(...),
    branch_id: str | None = Form(None),
    bal_mandal_id: str | None = Form(None),
    new_password: str = Form(""),
    is_active: str = Form("true"),
    next_url: str = Form("/super-admin/users"),
):
    target = db.get(User, user_id)
    if not target:
        return RedirectResponse("/super-admin/users?error=not_found", status_code=303)

    clean_username = username.strip().lower()
    existing = db.query(User).filter(User.username == clean_username, User.id != user_id).first()
    if existing:
        redirect_to = next_url if next_url and next_url.startswith("/") else "/super-admin/users"
        sep = "&" if "?" in redirect_to else "?"
        return RedirectResponse(f"{redirect_to}{sep}error=username_exists", status_code=303)

    clean_role = role.strip()
    if clean_role not in ["super_admin", "branch_admin", "sanchalak"]:
        clean_role = target.role

    if target.id == user.id:
        clean_role = "super_admin"
        target.is_active = True
    else:
        target.is_active = is_active.lower() in ("true", "1", "yes", "on")

    target.full_name = full_name.strip() or clean_username
    target.username = clean_username
    target.mobile = mobile.strip() if mobile else None
    target.role = clean_role

    if clean_role == "super_admin":
        target.branch_id = None
        target.bal_mandal_id = None
    elif clean_role == "branch_admin":
        target.branch_id = safe_int(branch_id)
        target.bal_mandal_id = None
    elif clean_role == "sanchalak":
        target.branch_id = safe_int(branch_id)
        m_id = safe_int(bal_mandal_id)
        target.bal_mandal_id = m_id
        if m_id and not target.branch_id:
            m = db.get(BalMandal, m_id)
            if m:
                target.branch_id = m.branch_id

    pwd = new_password.strip()
    if pwd:
        target.password_hash = hash_password(pwd)
        target.plain_password = pwd

    db.commit()
    redirect_to = next_url if next_url and next_url.startswith("/") else "/super-admin/users"
    sep = "&" if "?" in redirect_to else "?"
    return RedirectResponse(f"{redirect_to}{sep}user_updated=1", status_code=303)


@router.post("/events/{event_id}/complete")
def event_complete(
    event_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    next_url: str = Form("/super-admin/dashboard"),
):
    evt = db.get(Event, event_id)
    redirect_to = next_url if next_url and next_url.startswith("/") else "/super-admin/dashboard"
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
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    next_url: str = Form("/super-admin/dashboard"),
):
    evt = db.get(Event, event_id)
    redirect_to = next_url if next_url and next_url.startswith("/") else "/super-admin/dashboard"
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
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    branch_id: str | None = None,
):
    evt = (
        db.query(Event)
        .options(joinedload(Event.creator), joinedload(Event.branch), joinedload(Event.bal_mandal))
        .filter(Event.id == event_id)
        .first()
    )
    if not evt:
        return RedirectResponse("/super-admin/dashboard", status_code=303)

    branches = db.query(Branch).order_by(Branch.name).all()
    b_id = safe_int(branch_id) or (branches[0].id if branches else None)

    filter_bm_ids: list[int] = []
    if b_id:
        mandals = db.query(BalMandal).filter(BalMandal.branch_id == b_id).all()
        filter_bm_ids = [m.id for m in mandals]

    report = build_event_attendance_report(db, evt, scope_bm_ids=None, filter_bm_ids=filter_bm_ids)

    return templates.TemplateResponse(
        "super_admin/event_attendance.html",
        _ctx(
            request,
            user,
            active="events",
            event=evt,
            branches=branches,
            selected_branch=b_id,
            records=report["records"],
            total_event_present=report["total_event_present"],
            total_children=report["total_children"],
        ),
    )


@router.get("/settings")
def settings_page(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    cooldown_minutes = get_scan_cooldown_minutes(db)
    cooldown_label = format_cooldown_label(cooldown_minutes)
    hours_val, mins_val = divmod(cooldown_minutes, 60)
    return templates.TemplateResponse(
        "super_admin/settings.html",
        _ctx(
            request,
            user,
            active="settings",
            cooldown_minutes=cooldown_minutes,
            cooldown_label=cooldown_label,
            hours_val=hours_val,
            mins_val=mins_val,
        ),
    )


@router.post("/settings/cooldown")
def update_scan_cooldown(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    hours: str = Form("0"),
    minutes: str = Form("0"),
    cooldown_minutes: str | None = Form(None),
    next_url: str = Form("/super-admin/settings"),
):
    if cooldown_minutes is not None and cooldown_minutes.strip() != "":
        total_mins = safe_int(cooldown_minutes)
        if total_mins is None:
            total_mins = 120
    else:
        hrs_val = max(0, safe_int(hours) or 0)
        mins_val = max(0, safe_int(minutes) or 0)
        total_mins = hrs_val * 60 + mins_val

    set_scan_cooldown_minutes(db, total_mins)
    redirect_to = next_url if next_url and next_url.startswith("/super-admin/") else "/super-admin/settings"
    sep = "&" if "?" in redirect_to else "?"
    return RedirectResponse(f"{redirect_to}{sep}cooldown_saved=1", status_code=303)




