from __future__ import annotations

"""Generate 2-sheet Excel (.xlsx) attendance reports: Overall Report + Students Log."""

import io
from datetime import date, datetime
from typing import Iterable, Optional

from fastapi.responses import Response
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import Session, joinedload

from .models import Attendance, BalMandal, Branch, Child, User
from .weeks import format_dt, gujarati_month, ist_now

_BRAND_FILL = PatternFill("solid", fgColor="8A1F24")
_SECTION_FILL = PatternFill("solid", fgColor="F8ECEA")
_SUBHEADER_FILL = PatternFill("solid", fgColor="F1F5F9")
_ZEBRA_FILL = PatternFill("solid", fgColor="FAFAFB")
_TOTAL_FILL = PatternFill("solid", fgColor="EEF2FF")

_TITLE_FONT = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
_SECTION_FONT = Font(name="Calibri", size=11, bold=True, color="7D1C21")
_HEADER_FONT = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
_SUBHEADER_FONT = Font(name="Calibri", size=10, bold=True, color="1E293B")
_BODY_FONT = Font(name="Calibri", size=10, color="1E293B")
_BOLD_FONT = Font(name="Calibri", size=10, bold=True, color="0F172A")
_MUTED_FONT = Font(name="Calibri", size=9, italic=True, color="64748B")

_THIN_SIDE = Side(style="thin", color="CBD5E1")
_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)

LOG_HEADERS = [
    "Sr. No.",
    "Date",
    "Time (IST)",
    "Week",
    "Student Name",
    "Child Code",
    "Bal Mandal",
    "Branch",
    "City",
    "Sanchalak",
    "Status",
    "Session / Event",
    "Gender",
    "Standard / Grade",
    "Age",
    "Position",
    "Guardian Name",
    "Mobile Number",
    "Zone",
    "Leader Name",
    "Bus Route",
    "Address",
    "Marked By",
]


def _safe_cell(val: object) -> object:
    if isinstance(val, str) and val.startswith("="):
        return "'" + val
    return val


def _style_banner(ws, max_col: int, title: str, subtitle: str) -> int:
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max_col)
    c1 = ws.cell(row=1, column=1, value=title)
    c1.font = _TITLE_FONT
    c1.fill = _BRAND_FILL
    c1.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=max_col)
    c2 = ws.cell(row=2, column=1, value=subtitle)
    c2.font = _MUTED_FONT
    c2.fill = _SUBHEADER_FILL
    c2.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20
    return 4


def _write_section_title(ws, row: int, max_col: int, text: str) -> int:
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=max_col)
    cell = ws.cell(row=row, column=1, value=text)
    cell.font = _SECTION_FONT
    cell.fill = _SECTION_FILL
    cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[row].height = 22
    return row + 1


def _write_table(
    ws,
    start_row: int,
    headers: list[str],
    rows: list[list[object]],
    *,
    numeric_cols: set[int] | None = None,
    center_cols: set[int] | None = None,
    total_row: list[object] | None = None,
) -> int:
    numeric_cols = numeric_cols or set()
    center_cols = center_cols or set()
    r = start_row

    for idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=r, column=idx, value=h)
        cell.font = _HEADER_FONT
        cell.fill = _BRAND_FILL
        cell.border = _BORDER
        cell.alignment = Alignment(horizontal="center" if idx in center_cols else "left", vertical="center", wrap_text=True)
    ws.row_dimensions[r].height = 24
    r += 1

    for row_idx, values in enumerate(rows):
        fill = _ZEBRA_FILL if row_idx % 2 == 1 else PatternFill(fill_type=None)
        for col_idx, val in enumerate(values, start=1):
            cell = ws.cell(row=r, column=col_idx, value=_safe_cell(val))
            cell.font = _BODY_FONT
            if fill.fill_type:
                cell.fill = fill
            cell.border = _BORDER
            horiz = "right" if col_idx in numeric_cols else ("center" if col_idx in center_cols else "left")
            cell.alignment = Alignment(horizontal=horiz, vertical="center")
        ws.row_dimensions[r].height = 19
        r += 1

    if total_row:
        for col_idx, val in enumerate(total_row, start=1):
            cell = ws.cell(row=r, column=col_idx, value=_safe_cell(val))
            cell.font = _BOLD_FONT
            cell.fill = _TOTAL_FILL
            cell.border = _BORDER
            horiz = "right" if col_idx in numeric_cols else ("center" if col_idx in center_cols else "left")
            cell.alignment = Alignment(horizontal=horiz, vertical="center")
        ws.row_dimensions[r].height = 21
        r += 1

    return r + 1


def _auto_fit_columns(ws, min_width: int = 10, max_width: int = 38) -> None:
    for col in ws.columns:
        max_len = 0
        col_idx = col[0].column
        for cell in col:
            # Skip wide merged banner titles when sizing columns
            if cell.row in (1, 2):
                continue
            val = cell.value
            if val is None:
                continue
            text = str(val)
            longest_line = max((len(line) for line in text.splitlines()), default=0)
            if longest_line > max_len:
                max_len = longest_line
        ws.column_dimensions[get_column_letter(col_idx)].width = max(min_width, min(max_len + 4, max_width))


def _load_log_rows(
    db: Session,
    scoped_mandal_ids: list[int],
    *,
    year_val: Optional[int] = None,
    month_val: Optional[int] = None,
    week_val: Optional[int] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    child_ids: Optional[Iterable[int]] = None,
) -> list[list[object]]:
    if not scoped_mandal_ids:
        return []

    q = (
        db.query(Attendance)
        .join(Child, Attendance.child_id == Child.id)
        .options(
            joinedload(Attendance.child),
            joinedload(Attendance.bal_mandal).joinedload(BalMandal.branch),
            joinedload(Attendance.event),
        )
        .filter(
            Attendance.bal_mandal_id.in_(scoped_mandal_ids),
            Child.is_active.is_(True),
        )
    )
    if year_val is not None:
        q = q.filter(Attendance.year == year_val)
    if month_val is not None:
        q = q.filter(Attendance.month == month_val)
    if week_val is not None:
        q = q.filter(Attendance.week_number == week_val)
    if start_date is not None:
        q = q.filter(Attendance.attendance_date >= start_date)
    if end_date is not None:
        q = q.filter(Attendance.attendance_date <= end_date)
    if child_ids is not None:
        cid_list = list(child_ids)
        if not cid_list:
            return []
        q = q.filter(Attendance.child_id.in_(cid_list))

    records = q.order_by(
        Attendance.attendance_date.desc(),
        Attendance.scanned_at.desc(),
        Attendance.id.desc(),
    ).all()

    sanchalaks = (
        db.query(User.bal_mandal_id, User.full_name)
        .filter(User.role == "sanchalak", User.bal_mandal_id.in_(scoped_mandal_ids))
        .all()
    )
    sanchalak_map = {bm_id: name for bm_id, name in sanchalaks if bm_id and name}

    marker_ids = {rec.marked_by for rec in records if rec.marked_by}
    marker_map: dict[int, str] = {}
    if marker_ids:
        for uid, fname in db.query(User.id, User.full_name).filter(User.id.in_(marker_ids)).all():
            marker_map[uid] = fname

    rows: list[list[object]] = []
    for idx, rec in enumerate(records, start=1):
        child = rec.child
        mandal = rec.bal_mandal
        branch = mandal.branch if mandal else None
        date_str = rec.attendance_date.strftime("%d-%m-%Y") if rec.attendance_date else "—"
        time_str = format_dt(rec.scanned_at) if rec.scanned_at else "—"
        week_str = f"Week {rec.week_number}" if rec.week_number else "—"
        bus_val = (child.bus_route or "Bus") if (child and child.uses_bus) else "No"
        event_label = rec.event.title if rec.event else "Regular Sabha"
        status_label = (rec.status or "present").replace("_", " ").title()

        rows.append(
            [
                idx,
                date_str,
                time_str,
                week_str,
                child.name if child else "—",
                child.child_code if child else "—",
                mandal.name if mandal else "—",
                branch.name if branch else "—",
                branch.city if branch else "—",
                sanchalak_map.get(rec.bal_mandal_id, "—"),
                status_label,
                event_label,
                (child.gender or "—") if child else "—",
                (child.standard or "—") if child else "—",
                child.age if (child and child.age is not None) else "—",
                (child.position or "Student") if child else "—",
                (child.guardian_name or "—") if child else "—",
                (child.mobile_number or "—") if child else "—",
                (child.zone or "—") if child else "—",
                (child.leader_name or "—") if child else "—",
                bus_val,
                (child.address or "—") if child else "—",
                marker_map.get(rec.marked_by, "—") if rec.marked_by else "—",
            ]
        )
    return rows


def _populate_students_log_sheet(wb: Workbook, log_rows: list[list[object]], subtitle: str) -> None:
    ws = wb.create_sheet(title="Students Log")
    _style_banner(
        ws,
        len(LOG_HEADERS),
        "All Students Attendance Log",
        subtitle,
    )
    if log_rows:
        _write_table(
            ws,
            4,
            LOG_HEADERS,
            log_rows,
            numeric_cols={1, 15},
            center_cols={1, 2, 3, 4, 6, 11, 13, 15},
        )
        ws.freeze_panes = "A5"
    else:
        _write_table(ws, 4, LOG_HEADERS, [], center_cols={1})
        empty_cell = ws.cell(
            row=5,
            column=1,
            value="No student attendance scan logs recorded for the selected filters.",
        )
        empty_cell.font = _MUTED_FONT
        ws.merge_cells(start_row=5, start_column=1, end_row=5, end_column=len(LOG_HEADERS))
    _auto_fit_columns(ws)


def build_attendance_report_xlsx(
    db: Session,
    *,
    scope_label: str,
    scoped_mandal_ids: list[int],
    year_val: int,
    month_val: int,
    week_val: Optional[int],
    metrics: dict,
    breakdown_rows: list[dict],
    week_attendees: Optional[list[dict]] = None,
) -> bytes:
    """
    Build a 2-sheet Excel workbook for Standard Attendance Reports:
    Sheet 1: Overall Report (KPIs, Weekly Breakdown, Branch/Bal Mandal Breakdown)
    Sheet 2: Students Log (Every matching student attendance record with Date, Time, Student, Bal Mandal, Branch, etc.)
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "Overall Report"

    month_label = f"{gujarati_month(month_val)} {year_val}"
    period_label = f"{month_label} · Week {week_val}" if week_val else f"{month_label} (Full Month)"
    generated_str = ist_now().strftime("%d %b %Y, %I:%M %p IST")

    r = _style_banner(
        ws,
        10,
        f"Bal Mandal Attendance — Overall Report ({period_label})",
        f"Scope: {scope_label}  |  Generated: {generated_str}",
    )

    r = _write_section_title(ws, r, 10, "1. Summary KPIs")
    kpi_headers = [
        "Period",
        "Scope",
        "Enrolled Children",
        "Total Present Marks",
        "Total Absent Marks",
        "Unique Students Present",
        "Active Weeks / Sessions",
        "Attendance Rate (%)",
        "",
        "",
    ]
    kpi_row = [
        period_label,
        scope_label,
        metrics.get("total_children", 0),
        metrics.get("present", 0),
        metrics.get("absent", 0),
        metrics.get("unique_present", 0),
        metrics.get("active_sessions", 0),
        f"{metrics.get('rate', 0.0)}%",
        "",
        "",
    ]
    r = _write_table(
        ws,
        r,
        kpi_headers[:8],
        [kpi_row[:8]],
        numeric_cols={3, 4, 5, 6, 7, 8},
    )

    r = _write_section_title(ws, r, 10, "2. Week-by-Week Breakdown")
    week_table_rows = []
    for wk in metrics.get("week_rows", []):
        if week_val and wk["week"] != week_val:
            continue
        week_table_rows.append(
            [
                f"Week {wk['week']}",
                wk.get("children", 0),
                wk.get("present", 0),
                wk.get("absent", 0),
                f"{wk.get('rate', 0.0)}%",
            ]
        )
    r = _write_table(
        ws,
        r,
        ["Week", "Enrolled Children", "Present", "Absent", "Attendance %"],
        week_table_rows,
        numeric_cols={2, 3, 4, 5},
        center_cols={1},
    )

    if breakdown_rows:
        r = _write_section_title(ws, r, 10, "3. Branch & Bal Mandal Performance")
        b_headers = [
            "Branch",
            "City",
            "Bal Mandal",
            "Sanchalak",
            "Enrolled",
            "Sessions",
            "Unique Present",
            "Total Present Marks",
            "Avg Present / Session",
            "Attendance %",
        ]
        b_rows = [
            [
                item.get("branch", "—"),
                item.get("city", "—"),
                item.get("mandal", "—"),
                item.get("sanchalak", "—"),
                item.get("children", 0),
                item.get("sessions", 0),
                item.get("present", 0),
                item.get("slot_present", 0),
                item.get("avg_present", 0.0),
                f"{item.get('rate', 0.0)}%",
            ]
            for item in breakdown_rows
        ]
        r = _write_table(
            ws,
            r,
            b_headers,
            b_rows,
            numeric_cols={5, 6, 7, 8, 9, 10},
        )

    if week_attendees:
        r = _write_section_title(ws, r, 10, f"4. Student-Wise Status (Week {week_val})")
        s_rows = []
        for idx, wa in enumerate(week_attendees, start=1):
            c = wa["child"]
            s_rows.append(
                [
                    idx,
                    c.child_code,
                    c.name,
                    c.standard or "—",
                    c.mobile_number or "—",
                    "Present" if wa["status"] == "present" else "Absent",
                    format_dt(wa.get("scanned_at")) if wa.get("scanned_at") else "—",
                ]
            )
        _write_table(
            ws,
            r,
            ["Sr.", "Child Code", "Student Name", "Standard", "Mobile", "Status", "Scan Time (IST)"],
            s_rows,
            numeric_cols={1},
            center_cols={1, 2, 6, 7},
        )

    _auto_fit_columns(ws)

    log_rows = _load_log_rows(
        db,
        scoped_mandal_ids,
        year_val=year_val,
        month_val=month_val,
        week_val=week_val,
    )
    _populate_students_log_sheet(
        wb,
        log_rows,
        f"Scope: {scope_label}  |  Period: {period_label}  |  Total Log Entries: {len(log_rows)}  |  Generated: {generated_str}",
    )

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def xlsx_download_response(content: bytes, filename: str) -> Response:
    safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in (filename or "report.xlsx"))
    if not safe_name.endswith(".xlsx"):
        safe_name += ".xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "Cache-Control": "no-store",
        },
    )


def build_multi_month_report_xlsx(
    db: Session,
    *,
    scope_label: str,
    scoped_mandal_ids: list[int],
    summary: dict,
    search_q: str = "",
) -> bytes:
    """
    Build a 2-sheet Excel workbook for Multi-Month & 8-Week Attendance Summary:
    Sheet 1: Overall Report (KPIs + per-student summary & last 8 weeks)
    Sheet 2: Students Log (Every attendance scan log in the multi-month date window)
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "Overall Report"

    start_d: date = summary["start_date"]
    end_d: date = summary["end_date"]
    months = summary["months"]
    week_headers: list[str] = summary.get("week_headers", [])
    rows_data: list[dict] = summary.get("rows", [])
    generated_str = ist_now().strftime("%d %b %Y, %I:%M %p IST")
    range_str = f"{start_d.strftime('%d %b %Y')} to {end_d.strftime('%d %b %Y')} ({months} month{'s' if months != 1 else ''})"

    max_col = 11 + len(week_headers)
    r = _style_banner(
        ws,
        max_col,
        f"Bal Mandal Attendance — {months}-Month Overall Report",
        f"Scope: {scope_label}  |  Range: {range_str}" + (f"  |  Search: {search_q}" if search_q else "") + f"  |  Generated: {generated_str}",
    )

    r = _write_section_title(ws, r, max_col, "1. Summary KPIs")
    r = _write_table(
        ws,
        r,
        ["Total Students", "Total Present Marks", "Total Absent Marks", "Overall Attendance %", "Date Range"],
        [
            [
                summary.get("total_children", 0),
                summary.get("total_present", 0),
                summary.get("total_absent", 0),
                f"{summary.get('avg_rate', 0.0)}%",
                range_str,
            ]
        ],
        numeric_cols={1, 2, 3, 4},
    )

    r = _write_section_title(ws, r, max_col, "2. Student-Wise Multi-Month & Last 8-Week Overall Report")
    headers = [
        "Sr. No.",
        "Child Code",
        "Student Name",
        "Branch",
        "Bal Mandal",
        "Guardian",
        "Mobile",
        "Sessions",
        "Present",
        "Absent",
        "Attendance %",
        *[f"Wk {wh}" for wh in week_headers],
    ]
    table_rows = []
    matched_child_ids: list[int] = []
    for idx, item in enumerate(rows_data, start=1):
        c = item["child"]
        matched_child_ids.append(c.id)
        wk_vals = []
        for w in item.get("weeks_8", []):
            st = w.get("status")
            wk_vals.append("P" if st == "present" else ("A" if st == "absent" else "—"))
        table_rows.append(
            [
                idx,
                c.child_code,
                c.name,
                item.get("branch_name", "—"),
                item.get("mandal_name", "—"),
                c.guardian_name or "—",
                c.mobile_number or "—",
                item.get("sessions", 0),
                item.get("present", 0),
                item.get("absent", 0),
                f"{item.get('rate', 0.0)}%",
                *wk_vals,
            ]
        )

    _write_table(
        ws,
        r,
        headers,
        table_rows,
        numeric_cols={1, 8, 9, 10, 11},
        center_cols={1, 2, *range(12, 12 + len(week_headers))},
    )
    ws.freeze_panes = "A9"
    _auto_fit_columns(ws)

    filter_cids = matched_child_ids if search_q and search_q.strip() else None
    log_rows = _load_log_rows(
        db,
        scoped_mandal_ids,
        start_date=start_d,
        end_date=end_d,
        child_ids=filter_cids,
    )
    _populate_students_log_sheet(
        wb,
        log_rows,
        f"Scope: {scope_label}  |  Range: {range_str}  |  Total Log Entries: {len(log_rows)}  |  Generated: {generated_str}",
    )

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def xlsx_download_response(content: bytes, filename: str) -> Response:
    safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in (filename or "report.xlsx"))
    if not safe_name.endswith(".xlsx"):
        safe_name += ".xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "Cache-Control": "no-store",
        },
    )
