import json
from typing import Any, Dict, List, Optional, Set, Tuple

import frappe
from frappe import _
from frappe.utils import cint, flt, format_datetime, formatdate, getdate, now_datetime, nowdate
from liseniq.utils.login_util import get_current_active_company, global_website_context

STANDARD_CATEGORIES = [
    "Liderazgo",
    "Comunicación",
    "Bienestar",
    "Capacitación",
    "Reconocimiento",
    "Innovación",
    "Cultura",
    "Seguridad",
    "Diversidad e inclusión",
]

STANDARD_PRIORITIES = ["Baja", "Media", "Alta", "Crítica"]
STANDARD_PLAN_STATUSES = ["Borrador", "En ejecución", "Finalizado", "Cancelado"]
STANDARD_GOAL_STATUSES = [
    "Pendiente de evaluación",
    "Meta alcanzada",
    "Meta parcialmente alcanzada",
    "Meta no alcanzada",
]
STANDARD_SCOPE_TYPES = ["Medición", "Tema", "Dimensión", "Pregunta"]
STANDARD_TASK_STATUSES = ["Pendiente", "En progreso", "Finalizada"]
STANDARD_GOAL_TYPES = ["Cuantitativa", "Cualitativa"]

DEFAULT_SCALE_MIN = 1.0
DEFAULT_SCALE_MAX = 5.0

_SYSTEM_ROW_FIELDS = {
    "name",
    "owner",
    "creation",
    "modified",
    "modified_by",
    "parent",
    "parentfield",
    "parenttype",
    "idx",
    "docstatus",
    "doctype",
}


# Controlador principal de contexto para la vista de Gestión de Mejoras
def get_context(context):
    if frappe.session.user == "Guest":
        frappe.throw(
            _("Cliente aún no ha sido registrado. Por favor comunique al Administrador."),
            frappe.PermissionError,
        )

    context = global_website_context(context)
    context.no_cache = 1
    context.page_title = _("Gestión de Mejoras")
    context.no_breadcrumbs = True
    context.is_navbar_custom = True

    company = _get_user_company()
    context.active_company = company or ""

    dashboard_data = _fetch_dashboard_data(company=company, filters={})
    filter_options = _get_filter_options(company=company)

    context.initial_dashboard_json = frappe.as_json(dashboard_data)
    context.filter_options_json = frappe.as_json(filter_options)
    return context


# Obtiene la empresa activa en sesión del usuario actual
def _get_user_company() -> Optional[str]:
    try:
        return get_current_active_company(frappe.session.user)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "iq-action-plan: _get_user_company")
        return None


# Valida sesión activa y exige empresa en sesión
def _require_active_company() -> str:
    if frappe.session.user == "Guest":
        frappe.throw(_("No autorizado"), frappe.PermissionError)
    company = _get_user_company()
    if not company:
        frappe.throw(
            _("No se encontró una empresa activa asignada a tu sesión."),
            frappe.PermissionError,
        )
    return company


# Lee las opciones activas de qp_IQ_CatalogOptions asociadas a un mnemónico en qp_IQ_Catalog
def _get_action_plan_catalog_values(mnemonic: str, fallback: List[str]) -> List[str]:
    try:
        if frappe.db.exists("DocType", "qp_IQ_CatalogOptions"):
            rows = frappe.db.sql(
                """
                SELECT co.co_label
                FROM `tabqp_IQ_CatalogOptions` co
                INNER JOIN `tabqp_IQ_Catalog` c ON c.name = co.co_catalog
                WHERE IFNULL(co.co_is_active, 0) = 1
                  AND c.ca_mnemonico = %s
                  AND IFNULL(TRIM(co.co_label), '') != ''
                ORDER BY IFNULL(co.co_sort_order, 0) ASC, co.co_label ASC
                """,
                [mnemonic],
                as_dict=True,
            )
            values = [str(r.get("co_label")).strip() for r in rows if r.get("co_label")]
            if values:
                return values
    except Exception:
        frappe.log_error(
            frappe.get_traceback(),
            f"iq-action-plan: _get_action_plan_catalog_values ({mnemonic})",
        )
    return list(fallback)


# Obtiene el ID del estado 'Finalizada' en qp_IQ_SurveyStatus
def _get_status_name_finalizada() -> Optional[str]:
    return frappe.db.get_value("qp_IQ_SurveyStatus", {"se_status": "Finalizada"}, "name")


# Extrae el catálogo de categorías desde qp_IQ_TemplateCategory (id = name, label = qnc_category)
def _get_template_categories() -> List[Dict[str, str]]:
    try:
        rows = frappe.db.sql(
            """
            SELECT
                name AS id,
                COALESCE(NULLIF(TRIM(qnc_category), ''), name) AS label
            FROM `tabqp_IQ_TemplateCategory`
            WHERE IFNULL(TRIM(qnc_category), '') != ''
            ORDER BY label ASC
            """,
            as_dict=True,
        )
        seen_ids: Set[str] = set()
        categories: List[Dict[str, str]] = []
        for r in rows:
            cat_id = (r.get("id") or "").strip()
            cat_label = (r.get("label") or cat_id).strip()
            if cat_id and cat_id not in seen_ids:
                seen_ids.add(cat_id)
                categories.append({"id": cat_id, "label": cat_label})
        if categories:
            return categories
    except Exception:
        frappe.log_error(frappe.get_traceback(), "iq-action-plan: _get_template_categories")
    return [{"id": c, "label": c} for c in STANDARD_CATEGORIES]


# Resuelve el name (ID primario) de qp_IQ_TemplateCategory a partir de name o qnc_category
def _resolve_template_category_id(category_val: Optional[str]) -> str:
    val = (category_val or "").strip()
    if not val:
        return ""
    try:
        if frappe.db.exists("qp_IQ_TemplateCategory", val):
            return val
        rows = frappe.db.sql(
            """
            SELECT name
            FROM `tabqp_IQ_TemplateCategory`
            WHERE LOWER(TRIM(qnc_category)) = LOWER(TRIM(%s))
            LIMIT 1
            """,
            [val],
            as_dict=True,
        )
        if rows and rows[0].get("name"):
            return rows[0].get("name")
    except Exception:
        frappe.log_error(frappe.get_traceback(), "iq-action-plan: _resolve_template_category_id")
    return val


# Resuelve la etiqueta legible qnc_category de qp_IQ_TemplateCategory
def _resolve_template_category_label(category_id: Optional[str]) -> str:
    val = (category_id or "").strip()
    if not val:
        return ""
    try:
        label = frappe.db.get_value("qp_IQ_TemplateCategory", val, "qnc_category")
        if label and str(label).strip():
            return str(label).strip()
    except Exception:
        pass
    return val


# Lista las mediciones finalizadas pertenecientes a la empresa activa
def _get_company_finalized_surveys(company: Optional[str]) -> List[Dict[str, Any]]:
    if not company:
        return []

    status_finalizada = _get_status_name_finalizada()
    params: List[Any] = [company]
    status_clause = ""
    if status_finalizada:
        status_clause = (
            "AND (s.su_status = %s OR EXISTS ("
            "SELECT 1 FROM `tabqp_IQ_ActionPlan` ap "
            "WHERE ap.ap_origin_survey = s.name AND ap.ap_company = %s))"
        )
        params.extend([status_finalizada, company])

    sql = f"""
        SELECT
            s.name AS id,
            COALESCE(NULLIF(TRIM(s.su_name), ''), s.name) AS label,
            s.su_template AS template_id,
            s.su_start_date AS start_date,
            s.su_end_date AS end_date
        FROM `tabqp_IQ_Survey` s
        WHERE s.su_owner = %s
        {status_clause}
        ORDER BY s.modified DESC
    """
    try:
        rows = frappe.db.sql(sql, params, as_dict=True)
        return [
            {
                "id": r.get("id"),
                "label": r.get("label"),
                "template_id": r.get("template_id") or "",
                "start_date": str(r.get("start_date") or ""),
                "end_date": str(r.get("end_date") or ""),
            }
            for r in rows
            if r.get("id")
        ]
    except Exception:
        frappe.log_error(frappe.get_traceback(), "iq-action-plan: _get_company_finalized_surveys")
        return []


# Obtiene los IDs de Contact vinculados a la empresa activa (custom_company, Dynamic Link, qp_IQ_ContactCompany y User)
def _get_company_contact_ids(company: Optional[str]) -> Set[str]:
    if not company:
        return set()

    contact_ids: Set[str] = set()

    # 1. Vínculo directo en tabContact.custom_company
    if frappe.db.has_column("Contact", "custom_company"):
        rows = frappe.db.sql(
            "SELECT name FROM `tabContact` WHERE custom_company = %s",
            [company],
            as_dict=True,
        )
        contact_ids.update(r["name"] for r in rows if r.get("name"))

    # 2. Vínculo estándar en tabDynamic Link (Contact -> links -> qp_IQ_Company)
    dl_rows = frappe.db.sql(
        """
        SELECT DISTINCT dl.parent AS name
        FROM `tabDynamic Link` dl
        WHERE dl.parenttype = 'Contact'
          AND dl.link_doctype = 'qp_IQ_Company'
          AND dl.link_name = %s
        """,
        [company],
        as_dict=True,
    )
    contact_ids.update(r["name"] for r in dl_rows if r.get("name"))

    # 3. Vínculo en qp_IQ_ContactCompany (tabla hija de Contact o DocType relacional)
    if frappe.db.exists("DocType", "qp_IQ_ContactCompany"):
        meta = frappe.get_meta("qp_IQ_ContactCompany")
        company_field = next(
            (f.fieldname for f in meta.fields if f.fieldtype == "Link" and f.options == "qp_IQ_Company"),
            None,
        )
        if company_field:
            if cint(meta.istable):
                cc_rows = frappe.db.sql(
                    f"""
                    SELECT DISTINCT parent AS name
                    FROM `tabqp_IQ_ContactCompany`
                    WHERE parenttype = 'Contact' AND `{company_field}` = %s
                    """,
                    [company],
                    as_dict=True,
                )
                contact_ids.update(r["name"] for r in cc_rows if r.get("name"))
            else:
                contact_field = next(
                    (f.fieldname for f in meta.fields if f.fieldtype == "Link" and f.options == "Contact"),
                    None,
                )
                user_field = next(
                    (f.fieldname for f in meta.fields if f.fieldtype == "Link" and f.options == "User"),
                    None,
                )
                if contact_field:
                    cc_rows = frappe.db.sql(
                        f"""
                        SELECT DISTINCT `{contact_field}` AS name
                        FROM `tabqp_IQ_ContactCompany`
                        WHERE `{company_field}` = %s AND IFNULL(`{contact_field}`, '') != ''
                        """,
                        [company],
                        as_dict=True,
                    )
                    contact_ids.update(r["name"] for r in cc_rows if r.get("name"))
                if user_field:
                    cc_user_rows = frappe.db.sql(
                        f"""
                        SELECT DISTINCT c.name AS name
                        FROM `tabContact` c
                        INNER JOIN `tabqp_IQ_ContactCompany` cc
                            ON (cc.`{user_field}` = c.user OR cc.`{user_field}` = c.email_id)
                        WHERE cc.`{company_field}` = %s
                          AND (IFNULL(c.user, '') != '' OR IFNULL(c.email_id, '') != '')
                        """,
                        [company],
                        as_dict=True,
                    )
                    contact_ids.update(r["name"] for r in cc_user_rows if r.get("name"))

    # 4. Vínculo desde tabUser.custom_company si existe el campo en User
    if frappe.db.has_column("User", "custom_company"):
        u_rows = frappe.db.sql(
            """
            SELECT DISTINCT c.name AS name
            FROM `tabContact` c
            INNER JOIN `tabUser` u ON (u.name = c.user OR u.email = c.email_id)
            WHERE u.custom_company = %s AND IFNULL(u.enabled, 1) = 1
            """,
            [company],
            as_dict=True,
        )
        contact_ids.update(r["name"] for r in u_rows if r.get("name"))

    return contact_ids


# Obtiene todos los usuarios/contactos activos pertenecientes a la empresa en sesión
def _get_company_contacts(company: Optional[str]) -> List[Dict[str, str]]:
    if not company:
        return []

    try:
        contact_ids = _get_company_contact_ids(company)
        if not contact_ids:
            return []

        rows = frappe.db.sql(
            """
            SELECT
                c.name AS id,
                COALESCE(
                    NULLIF(TRIM(CONCAT_WS(' ', c.first_name, c.middle_name, c.last_name)), ''),
                    NULLIF(TRIM(u.full_name), ''),
                    NULLIF(TRIM(c.email_id), ''),
                    c.name
                ) AS label,
                COALESCE(NULLIF(TRIM(c.email_id), ''), NULLIF(TRIM(c.user), ''), '') AS email
            FROM `tabContact` c
            LEFT JOIN `tabUser` u ON u.name = c.user
            WHERE c.name IN %(contact_ids)s
              AND (u.name IS NULL OR IFNULL(u.enabled, 1) = 1)
            ORDER BY label ASC
            """,
            {"contact_ids": tuple(contact_ids)},
            as_dict=True,
        )
        return [
            {
                "id": r.get("id"),
                "label": r.get("label"),
                "email": r.get("email") or "",
            }
            for r in rows
            if r.get("id")
        ]
    except Exception:
        frappe.log_error(frappe.get_traceback(), "iq-action-plan: _get_company_contacts")
        return []


# Obtiene los años únicos de inicio o fecha objetivo para los planes de la empresa activa
def _get_available_years(company: Optional[str]) -> List[int]:
    current_year = getdate(nowdate()).year
    if not company:
        return [current_year]

    sql = """
        SELECT DISTINCT yr FROM (
            SELECT YEAR(ap_start_date) AS yr
            FROM `tabqp_IQ_ActionPlan`
            WHERE ap_company = %s AND ap_start_date IS NOT NULL
            UNION
            SELECT YEAR(ap_target_date) AS yr
            FROM `tabqp_IQ_ActionPlan`
            WHERE ap_company = %s AND ap_target_date IS NOT NULL
        ) AS years_union
        WHERE yr IS NOT NULL AND yr > 0
        ORDER BY yr DESC
    """
    rows = frappe.db.sql(sql, [company, company], as_dict=True)
    years = [cint(r.get("yr")) for r in rows if r.get("yr")]
    if current_year not in years:
        years.append(current_year)
    return sorted(list(set(years)), reverse=True)


# Agrupa los catálogos de opciones para los selectores de filtros y asistente
def _get_filter_options(company: Optional[str]) -> Dict[str, Any]:
    return {
        "statuses": _get_action_plan_catalog_values("AP_STATUS", STANDARD_PLAN_STATUSES),
        "goal_statuses": _get_action_plan_catalog_values("AP_GOAL_STATUS", STANDARD_GOAL_STATUSES),
        "categories": _get_template_categories(),
        "priorities": _get_action_plan_catalog_values("AP_PRIORITY", STANDARD_PRIORITIES),
        "scope_types": _get_action_plan_catalog_values("AP_SCOPE_TYPE", STANDARD_SCOPE_TYPES),
        "task_statuses": _get_action_plan_catalog_values("AP_TASK_STATUS", STANDARD_TASK_STATUSES),
        "goal_types": STANDARD_GOAL_TYPES,
        "responsibles": _get_company_contacts(company),
        "surveys": _get_company_finalized_surveys(company),
        "years": _get_available_years(company),
    }


# Construye la cláusula WHERE parametrizada asegurando ap.ap_company = company
def _build_where_clause(company: str, filters: Dict[str, Any]) -> Tuple[str, List[Any]]:
    conditions = ["ap.ap_company = %s"]
    params: List[Any] = [company]

    search = (filters.get("search") or "").strip()
    if search:
        conditions.append("LOWER(ap.ap_name) LIKE LOWER(%s)")
        params.append(f"%{search}%")

    status = (filters.get("status") or "").strip()
    if status:
        conditions.append("ap.ap_status = %s")
        params.append(status)

    goal_status = (filters.get("goal_status") or "").strip()
    if goal_status:
        conditions.append("ap.ap_goal_status = %s")
        params.append(goal_status)

    responsible = (filters.get("responsible") or "").strip()
    if responsible:
        conditions.append("ap.ap_responsible = %s")
        params.append(responsible)

    category = (filters.get("category") or "").strip()
    if category:
        conditions.append(
            "(ap.ap_category = %s OR ap.ap_category IN ("
            "SELECT tc_f.name FROM `tabqp_IQ_TemplateCategory` tc_f "
            "WHERE LOWER(TRIM(tc_f.qnc_category)) = LOWER(TRIM(%s))"
            ") OR LOWER(TRIM(ap.ap_category)) = LOWER(TRIM(%s)))"
        )
        params.extend([category, category, category])

    priority = (filters.get("priority") or "").strip()
    if priority:
        conditions.append("ap.ap_priority = %s")
        params.append(priority)

    origin_survey = (filters.get("origin_survey") or "").strip()
    if origin_survey:
        conditions.append("ap.ap_origin_survey = %s")
        params.append(origin_survey)

    year = (filters.get("year") or "").strip()
    if year and cint(year) > 0:
        yr_int = cint(year)
        conditions.append("(YEAR(ap.ap_start_date) = %s OR YEAR(ap.ap_target_date) = %s)")
        params.extend([yr_int, yr_int])

    return " AND ".join(conditions), params


# Estructura base de KPIs en cero
def _empty_kpis() -> Dict[str, int]:
    return {
        "active_plans": 0,
        "finished_plans": 0,
        "achieved_goals": 0,
        "pending_eval_goals": 0,
        "pending_tasks": 0,
        "overdue_tasks": 0,
        "total_plans": 0,
    }


def _fetch_dashboard_data(
    company: Optional[str],
    filters: Optional[Dict[str, Any]] = None,
    limit: int = 200,
) -> Dict[str, Any]:
    """
    Consulta agregada de KPIs y listado de planes para la empresa activa.
    Resuelve medición, categoría y contacto con LEFT JOIN evitando consultas N+1.
    """
    if not company:
        return {"kpis": _empty_kpis(), "items": []}

    filters = filters or {}
    where_sql, params = _build_where_clause(company, filters)

    kpi_sql = f"""
        SELECT
            COUNT(ap.name) AS total_plans,
            COALESCE(SUM(CASE WHEN ap.ap_status = 'En ejecución' THEN 1 ELSE 0 END), 0) AS active_plans,
            COALESCE(SUM(CASE WHEN ap.ap_status = 'Finalizado' THEN 1 ELSE 0 END), 0) AS finished_plans,
            COALESCE(SUM(CASE WHEN ap.ap_goal_status = 'Meta alcanzada' THEN 1 ELSE 0 END), 0) AS achieved_goals,
            COALESCE(SUM(CASE WHEN ap.ap_goal_status = 'Pendiente de evaluación' THEN 1 ELSE 0 END), 0) AS pending_eval_goals,
            COALESCE(SUM(ap.ap_pending_tasks), 0) AS pending_tasks,
            COALESCE(SUM(ap.ap_overdue_tasks), 0) AS overdue_tasks
        FROM `tabqp_IQ_ActionPlan` ap
        WHERE {where_sql}
    """
    kpi_row = frappe.db.sql(kpi_sql, params, as_dict=True)
    kpi_raw = kpi_row[0] if kpi_row else {}

    kpis = {
        "total_plans": cint(kpi_raw.get("total_plans")),
        "active_plans": cint(kpi_raw.get("active_plans")),
        "finished_plans": cint(kpi_raw.get("finished_plans")),
        "achieved_goals": cint(kpi_raw.get("achieved_goals")),
        "pending_eval_goals": cint(kpi_raw.get("pending_eval_goals")),
        "pending_tasks": cint(kpi_raw.get("pending_tasks")),
        "overdue_tasks": cint(kpi_raw.get("overdue_tasks")),
    }

    has_goal_type = frappe.db.has_column("qp_IQ_ActionPlan", "ap_goal_type")
    has_qual_goal = frappe.db.has_column("qp_IQ_ActionPlan", "ap_qualitative_goal")
    extra_cols = ""
    if has_goal_type:
        extra_cols += ", ap.ap_goal_type"
    if has_qual_goal:
        extra_cols += ", ap.ap_qualitative_goal"

    list_sql = f"""
        SELECT
            ap.name,
            ap.ap_name,
            ap.ap_company,
            ap.ap_objective,
            ap.ap_description,
            ap.ap_category,
            COALESCE(NULLIF(TRIM(tc.qnc_category), ''), ap.ap_category) AS category_name,
            ap.ap_priority,
            ap.ap_status,
            ap.ap_goal_status,
            ap.ap_responsible,
            COALESCE(
                NULLIF(TRIM(CONCAT_WS(' ', c.first_name, c.middle_name, c.last_name)), ''),
                NULLIF(TRIM(c.email_id), ''),
                ap.ap_responsible
            ) AS responsible_name,
            ap.ap_origin_survey,
            COALESCE(NULLIF(TRIM(s.su_name), ''), ap.ap_origin_survey) AS origin_survey_name,
            ap.ap_scope_type,
            ap.ap_scope_label,
            ap.ap_dimension,
            ap.ap_topic,
            ap.ap_question,
            ap.ap_initial_score,
            ap.ap_target_score,
            ap.ap_expected_increment,
            ap.ap_scale_min,
            ap.ap_scale_max,
            ap.ap_posterior_score,
            ap.ap_goal_achievement_pct,
            ap.ap_total_tasks,
            ap.ap_completed_tasks,
            ap.ap_pending_tasks,
            ap.ap_overdue_tasks,
            ap.ap_progress_pct,
            ap.ap_start_date,
            ap.ap_target_date,
            ap.modified
            {extra_cols}
        FROM `tabqp_IQ_ActionPlan` ap
        LEFT JOIN `tabqp_IQ_Survey` s ON s.name = ap.ap_origin_survey
        LEFT JOIN `tabqp_IQ_TemplateCategory` tc ON tc.name = ap.ap_category
        LEFT JOIN `tabContact` c ON c.name = ap.ap_responsible
        WHERE {where_sql}
        ORDER BY ap.modified DESC
        LIMIT %s
    """
    list_params = list(params) + [cint(limit) or 200]
    rows = frappe.db.sql(list_sql, list_params, as_dict=True)

    today = getdate(nowdate())
    items: List[Dict[str, Any]] = []

    for r in rows:
        total_tasks = cint(r.get("ap_total_tasks"))
        completed_tasks = cint(r.get("ap_completed_tasks"))
        pending_tasks = cint(r.get("ap_pending_tasks"))
        overdue_tasks = cint(r.get("ap_overdue_tasks"))

        if total_tasks > 0:
            progress_pct = round(
                flt(r.get("ap_progress_pct")) or ((completed_tasks / total_tasks) * 100.0),
                0,
            )
        else:
            progress_pct = 0.0
        progress_pct = max(0.0, min(100.0, progress_pct))

        target_date = r.get("ap_target_date")
        start_date = r.get("ap_start_date")
        is_target_overdue = False
        if target_date and r.get("ap_status") not in ("Finalizado", "Cancelado"):
            try:
                is_target_overdue = getdate(target_date) < today
            except Exception:
                is_target_overdue = False

        scope_type = (r.get("ap_scope_type") or "").strip()
        scope_label = (r.get("ap_scope_label") or "").strip()
        if not scope_label:
            scope_label = _resolve_scope_display_label(
                origin_survey_name=r.get("origin_survey_name") or "-",
                scope_type=scope_type,
                dimension=r.get("ap_dimension"),
                topic=r.get("ap_topic"),
                question=r.get("ap_question"),
            )

        items.append(
            {
                "name": r.get("name"),
                "ap_name": r.get("ap_name") or r.get("name"),
                "ap_company": r.get("ap_company") or company,
                "ap_objective": r.get("ap_objective") or "",
                "ap_description": r.get("ap_description") or "",
                "ap_category": r.get("ap_category") or "",
                "category_name": r.get("category_name") or r.get("ap_category") or "",
                "ap_priority": r.get("ap_priority") or "Media",
                "ap_status": r.get("ap_status") or "Borrador",
                "ap_goal_status": r.get("ap_goal_status") or "Pendiente de evaluación",
                "ap_goal_type": (r.get("ap_goal_type") or "").strip() if has_goal_type else "",
                "ap_qualitative_goal": (r.get("ap_qualitative_goal") or "").strip() if has_qual_goal else "",
                "ap_responsible": r.get("ap_responsible") or "",
                "responsible_name": r.get("responsible_name") or "-",
                "ap_origin_survey": r.get("ap_origin_survey") or "",
                "origin_survey_name": r.get("origin_survey_name") or "-",
                "ap_scope_type": scope_type,
                "ap_scope_label": scope_label,
                "ap_dimension": r.get("ap_dimension") or "",
                "ap_topic": r.get("ap_topic") or "",
                "ap_question": r.get("ap_question") or "",
                "ap_initial_score": flt(r.get("ap_initial_score"), 2),
                "ap_target_score": flt(r.get("ap_target_score"), 2),
                "ap_expected_increment": flt(r.get("ap_expected_increment"), 2),
                "ap_scale_min": flt(
                    r.get("ap_scale_min") if r.get("ap_scale_min") is not None else DEFAULT_SCALE_MIN, 2
                ),
                "ap_scale_max": flt(
                    r.get("ap_scale_max") if r.get("ap_scale_max") is not None else DEFAULT_SCALE_MAX, 2
                ),
                "ap_total_tasks": total_tasks,
                "ap_completed_tasks": completed_tasks,
                "ap_pending_tasks": pending_tasks,
                "ap_overdue_tasks": overdue_tasks,
                "ap_progress_pct": progress_pct,
                "ap_start_date": str(start_date) if start_date else "",
                "ap_start_date_formatted": formatdate(start_date, "dd MMM yyyy") if start_date else "-",
                "ap_target_date": str(target_date) if target_date else "",
                "ap_target_date_formatted": formatdate(target_date, "dd MMM yyyy") if target_date else "-",
                "is_target_overdue": is_target_overdue,
            }
        )

    return {"kpis": kpis, "items": items}


# Resuelve la etiqueta legible de alcance (dt_title para Tema/Dimensión y qn_statement para Pregunta)
def _resolve_scope_display_label(
    origin_survey_name: str,
    scope_type: str,
    dimension: Optional[str] = None,
    topic: Optional[str] = None,
    question: Optional[str] = None,
) -> str:
    if scope_type == "Pregunta" and question:
        stmt = frappe.db.get_value("qp_IQ_Question", question, "qn_statement")
        return (stmt or question).strip()
    if scope_type == "Dimensión" and dimension:
        d_title = frappe.db.get_value("qp_IQ_DemographicType", dimension, "dt_title")
        return (d_title or dimension).strip()
    if scope_type == "Tema" and topic:
        t_title = frappe.db.get_value("qp_IQ_DemographicType", topic, "dt_title")
        return (t_title or topic).strip()
    return origin_survey_name or "-"


# Extrae posibles IDs de preguntas desde child tables, diccionarios o texto JSON (sin recursividad)
def _extract_tokens_from_field(raw_val: Any) -> Set[str]:
    tokens: Set[str] = set()
    if not raw_val:
        return tokens

    if isinstance(raw_val, str):
        text = raw_val.strip()
        if not text:
            return tokens
        if text[0] in ("[", "{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, str) and 0 < len(item.strip()) <= 140:
                            tokens.add(item.strip())
                        elif isinstance(item, dict):
                            for k, v in item.items():
                                if k not in _SYSTEM_ROW_FIELDS and isinstance(v, str):
                                    t = v.strip()
                                    if 0 < len(t) <= 140:
                                        tokens.add(t)
                    return tokens
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        if isinstance(k, str) and 0 < len(k.strip()) <= 140:
                            tokens.add(k.strip())
                        if isinstance(v, str) and 0 < len(v.strip()) <= 140:
                            tokens.add(v.strip())
                    return tokens
            except Exception:
                pass
        if len(text) <= 140:
            tokens.add(text)
        return tokens

    if isinstance(raw_val, (list, tuple, set)):
        for item in raw_val:
            if isinstance(item, str):
                t = item.strip()
                if 0 < len(t) <= 140:
                    tokens.add(t)
            elif hasattr(item, "as_dict"):
                row_dict = item.as_dict()
                for field_name, cell_val in row_dict.items():
                    if field_name not in _SYSTEM_ROW_FIELDS and isinstance(cell_val, str):
                        t = cell_val.strip()
                        if 0 < len(t) <= 140:
                            tokens.add(t)
            elif isinstance(item, dict):
                for field_name, cell_val in item.items():
                    if field_name not in _SYSTEM_ROW_FIELDS and isinstance(cell_val, str):
                        t = cell_val.strip()
                        if 0 < len(t) <= 140:
                            tokens.add(t)

    return tokens


# Obtiene los IDs de preguntas vinculadas a una medición (su_questions, tp_questions y Survey Response)
def _get_survey_question_ids(survey_name: str) -> List[str]:
    if not survey_name or not frappe.db.exists("qp_IQ_Survey", survey_name):
        return []

    candidates: Set[str] = set()
    survey_doc = frappe.get_doc("qp_IQ_Survey", survey_name)

    # 1. Preguntas directas de la medición (su_questions)
    candidates.update(_extract_tokens_from_field(survey_doc.get("su_questions")))

    # 2. Preguntas de la plantilla asociada (su_template -> tp_questions)
    template_id = (survey_doc.get("su_template") or "").strip()
    if template_id and frappe.db.exists("qp_IQ_Template", template_id):
        tmpl_doc = frappe.get_doc("qp_IQ_Template", template_id)
        candidates.update(_extract_tokens_from_field(tmpl_doc.get("tp_questions")))

    # 3. Preguntas presentes en las respuestas registradas (Survey Response) de esa medición
    su_name = (survey_doc.get("su_name") or survey_name).strip()
    responses = frappe.get_all(
        "Survey Response",
        filters={"survey": ["in", [survey_name, su_name]]},
        pluck="response_json",
        ignore_permissions=True,
    )
    for resp_json in responses:
        if not resp_json:
            continue
        try:
            parsed = json.loads(resp_json)
            if isinstance(parsed, dict):
                for q_key in parsed.keys():
                    if isinstance(q_key, str) and 0 < len(q_key.strip()) <= 140:
                        candidates.add(q_key.strip())
        except Exception:
            continue

    if not candidates:
        return []

    matched = frappe.db.sql(
        "SELECT name FROM `tabqp_IQ_Question` WHERE name IN %(cands)s",
        {"cands": tuple(candidates)},
        as_dict=True,
    )
    return [r["name"] for r in matched if r.get("name")]


# Arma los catálogos con jerarquía Tema (superior) -> Dimensión -> Pregunta para las mediciones del cliente
def _get_survey_linked_scope_data(survey_names: List[str], company: str) -> Dict[str, Any]:
    empty_result: Dict[str, Any] = {
        "topics": [],
        "all_topics": [],
        "dimensions": [],
        "all_dimensions": [],
        "questions": [],
        "all_questions": [],
    }

    question_id_set: Set[str] = set()
    for s_name in survey_names:
        if s_name:
            question_id_set.update(_get_survey_question_ids(s_name))

    if not question_id_set:
        return empty_result

    status_clause = ""
    if frappe.db.has_column("qp_IQ_Question", "qn_status"):
        status_clause = "AND IFNULL(q.qn_status, 'Activa') NOT IN ('Archivada', 'Eliminada')"

    q_rows = frappe.db.sql(
        f"""
        SELECT
            q.name AS id,
            COALESCE(NULLIF(TRIM(q.qn_statement), ''), q.name) AS label,
            q.qp_topic AS topic,
            COALESCE(NULLIF(TRIM(dtt.dt_title), ''), q.qp_topic) AS topic_label,
            q.qn_demographic AS dimension,
            COALESCE(NULLIF(TRIM(dtd.dt_title), ''), q.qn_demographic) AS dimension_label
        FROM `tabqp_IQ_Question` q
        LEFT JOIN `tabqp_IQ_DemographicType` dtt ON dtt.name = q.qp_topic
        LEFT JOIN `tabqp_IQ_DemographicType` dtd ON dtd.name = q.qn_demographic
        WHERE q.name IN %(q_ids)s
          {status_clause}
        ORDER BY q.modified DESC
        """,
        {"q_ids": tuple(question_id_set)},
        as_dict=True,
    )

    topics_by_id: Dict[str, str] = {}
    dimensions_by_id: Dict[str, str] = {}
    dimension_topics_map: Dict[str, Set[str]] = {}
    all_questions: List[Dict[str, Any]] = []

    for r in q_rows:
        q_id = (r.get("id") or "").strip()
        if not q_id:
            continue
        top_id = (r.get("topic") or "").strip()
        top_label = (r.get("topic_label") or top_id).strip()
        dim_id = (r.get("dimension") or "").strip()
        dim_label = (r.get("dimension_label") or dim_id).strip()

        if top_id:
            topics_by_id[top_id] = top_label
        if dim_id:
            dimensions_by_id[dim_id] = dim_label
            if top_id:
                dimension_topics_map.setdefault(dim_id, set()).add(top_id)

        all_questions.append(
            {
                "id": q_id,
                "label": (r.get("label") or q_id).strip(),
                "topic": top_id,
                "topic_label": top_label,
                "dimension": dim_id,
                "dimension_label": dim_label,
            }
        )

    all_topics_list = sorted(
        [{"id": t_id, "label": t_lbl} for t_id, t_lbl in topics_by_id.items()],
        key=lambda x: (x["label"] or "").lower(),
    )

    all_dimensions_list = sorted(
        [
            {
                "id": d_id,
                "label": d_lbl,
                "topics": sorted(list(dimension_topics_map.get(d_id, set()))),
            }
            for d_id, d_lbl in dimensions_by_id.items()
        ],
        key=lambda x: (x["label"] or "").lower(),
    )

    return {
        "topics": all_topics_list,
        "all_topics": all_topics_list,
        "dimensions": all_dimensions_list,
        "all_dimensions": all_dimensions_list,
        "questions": all_questions,
        "all_questions": all_questions,
    }


# Obtiene los tipos de pregunta puntuables (Likert y NPS) igual que en los reportes generales
def _get_scorable_question_types() -> Tuple[Set[str], Set[str]]:
    all_q_types = frappe.get_all(
        "qp_IQ_QuestionType",
        fields=["name", "qnt_mnemonico", "qnt_type_name"],
        ignore_permissions=True,
    )
    valid_types: Set[str] = set()
    nps_types: Set[str] = set()

    for qt in all_q_types:
        q_type_id = qt.get("name")
        if not q_type_id:
            continue
        mnemonic = (qt.get("qnt_mnemonico") or "").strip()
        type_name = (qt.get("qnt_type_name") or "").strip().lower()

        if mnemonic in ("scale_likert", "score_nps") or "likert" in type_name:
            valid_types.add(q_type_id)
        if mnemonic == "score_nps":
            nps_types.add(q_type_id)

    return valid_types, nps_types


# Convierte una respuesta numérica a escala Likert (1-5); las NPS (0-10) se mapean igual que en report_by_engagement.py
def _normalize_response_score(raw_answer: Any, is_nps: bool) -> Optional[float]:
    try:
        val = float(raw_answer)
    except (ValueError, TypeError):
        return None

    if is_nps:
        if val <= 2:
            return 1.0
        if val <= 4:
            return 2.0
        if val <= 6:
            return 3.0
        if val <= 8:
            return 4.0
        return 5.0

    return val


# Calcula el promedio simple de respuestas en Survey Response igual que los gráficos generales (escala 1-5)
def _calculate_survey_scope_average(
    survey_name: str,
    scope_type: str,
    dimension: str = "",
    dimension_label: str = "",
    topic: str = "",
    topic_label: str = "",
    question: str = "",
) -> Optional[float]:
    valid_types, nps_types = _get_scorable_question_types()
    if not valid_types:
        return None

    valid_questions_data = frappe.get_all(
        "qp_IQ_Question",
        filters={"qn_type": ["in", list(valid_types)]},
        fields=["name", "qn_demographic", "qp_topic", "qn_type"],
        ignore_permissions=True,
    )
    if not valid_questions_data:
        return None

    demo_types = frappe.get_all(
        "qp_IQ_DemographicType",
        fields=["name", "dt_title"],
        ignore_permissions=True,
    )
    demo_title_map = {
        d.name: (d.dt_title or d.name).strip().lower()
        for d in demo_types
        if d.name
    }

    target_dim_title = (dimension_label or "").strip().lower()
    target_topic_title = (topic_label or "").strip().lower()
    effective_scope = (scope_type or "").strip() or "Medición"

    target_questions: Set[str] = set()
    nps_questions: Set[str] = set()

    for q in valid_questions_data:
        q_id = q.name
        if q.qn_type in nps_types:
            nps_questions.add(q_id)

        if effective_scope == "Medición":
            target_questions.add(q_id)
        elif effective_scope == "Tema":
            q_topic = (q.qp_topic or "").strip()
            q_topic_title = demo_title_map.get(q_topic, "")
            if q_topic == topic or (target_topic_title and q_topic_title == target_topic_title):
                target_questions.add(q_id)
        elif effective_scope == "Dimensión":
            q_dim = (q.qn_demographic or "").strip()
            q_dim_title = demo_title_map.get(q_dim, "")
            match_dim = q_dim == dimension or (target_dim_title and q_dim_title == target_dim_title)
            if match_dim:
                if topic or target_topic_title:
                    q_topic = (q.qp_topic or "").strip()
                    q_topic_title = demo_title_map.get(q_topic, "")
                    if q_topic == topic or (target_topic_title and q_topic_title == target_topic_title):
                        target_questions.add(q_id)
                else:
                    target_questions.add(q_id)
        elif effective_scope == "Pregunta":
            if q_id == question:
                target_questions.add(q_id)

    if not target_questions:
        return None

    su_name = frappe.db.get_value("qp_IQ_Survey", survey_name, "su_name") or survey_name
    survey_responses = frappe.get_all(
        "Survey Response",
        filters={"survey": ["in", [survey_name, su_name]]},
        pluck="response_json",
        ignore_permissions=True,
    )

    total_score = 0.0
    total_answers = 0

    for resp_json in survey_responses:
        if not resp_json:
            continue
        try:
            data = json.loads(resp_json)
        except Exception:
            continue

        if not isinstance(data, dict):
            continue

        for q_name, answer in data.items():
            if q_name not in target_questions:
                continue
            val = _normalize_response_score(answer, q_name in nps_questions)
            if val is not None:
                total_score += val
                total_answers += 1

    if total_answers == 0:
        return None

    return round(total_score / total_answers, 2)


# Normaliza filtros recibidos como JSON string, diccionario o parámetros sueltos
def _parse_filters_arg(
    filters: Optional[Any] = None,
    search: Optional[str] = None,
    status: Optional[str] = None,
    goal_status: Optional[str] = None,
    responsible: Optional[str] = None,
    category: Optional[str] = None,
    priority: Optional[str] = None,
    origin_survey: Optional[str] = None,
    year: Optional[str] = None,
) -> Dict[str, Any]:
    parsed: Dict[str, Any] = {}
    if isinstance(filters, str) and filters.strip():
        try:
            parsed = json.loads(filters)
        except Exception:
            parsed = {}
    elif isinstance(filters, dict):
        parsed = dict(filters)

    explicit_args = {
        "search": search,
        "status": status,
        "goal_status": goal_status,
        "responsible": responsible,
        "category": category,
        "priority": priority,
        "origin_survey": origin_survey,
        "year": year,
    }
    for key, val in explicit_args.items():
        if val is not None:
            parsed[key] = val

    return parsed


# Endpoint AJAX para consultar KPIs y planes filtrados por la empresa activa
@frappe.whitelist()
def get_action_plans_dashboard(
    filters: Optional[Any] = None,
    search: Optional[str] = None,
    status: Optional[str] = None,
    goal_status: Optional[str] = None,
    responsible: Optional[str] = None,
    category: Optional[str] = None,
    priority: Optional[str] = None,
    origin_survey: Optional[str] = None,
    year: Optional[str] = None,
) -> Dict[str, Any]:
    if frappe.session.user == "Guest":
        frappe.throw(_("No autorizado"), frappe.PermissionError)

    company = _get_user_company()
    if not company:
        return {"kpis": _empty_kpis(), "items": [], "active_company": ""}

    normalized_filters = _parse_filters_arg(
        filters=filters,
        search=search,
        status=status,
        goal_status=goal_status,
        responsible=responsible,
        category=category,
        priority=priority,
        origin_survey=origin_survey,
        year=year,
    )

    data = _fetch_dashboard_data(company=company, filters=normalized_filters)
    data["active_company"] = company
    return data


@frappe.whitelist()
def get_survey_scope_options(
    survey_name: Optional[str] = None,
    scope_type: Optional[str] = None,
    dimension: Optional[str] = None,
    topic: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Obtiene los catálogos del Paso 2 (Alcance) con jerarquía Tema (superior) -> Dimensión -> Pregunta
    para la medición seleccionada del cliente (o todas sus mediciones si no se envía una).
    """
    company = _require_active_company()
    survey_id = (survey_name or "").strip()

    if survey_id:
        survey_owner = frappe.db.get_value("qp_IQ_Survey", survey_id, "su_owner")
        if survey_owner and survey_owner != company:
            frappe.throw(_("No tienes permisos sobre esta medición."), frappe.PermissionError)
        target_surveys = [survey_id]
    else:
        target_surveys = [s["id"] for s in _get_company_finalized_surveys(company) if s.get("id")]

    if not target_surveys:
        return {
            "topics": [],
            "all_topics": [],
            "dimensions": [],
            "all_dimensions": [],
            "questions": [],
            "all_questions": [],
        }

    scope_data = _get_survey_linked_scope_data(survey_names=target_surveys, company=company)
    all_topics = scope_data.get("all_topics") or []
    all_dimensions = scope_data.get("all_dimensions") or []
    all_questions = scope_data.get("all_questions") or []

    topic_filter = (topic or "").strip()
    dim_filter = (dimension or "").strip()

    if topic_filter:
        dimensions = [
            d
            for d in all_dimensions
            if isinstance(d.get("topics"), list) and topic_filter in d.get("topics", [])
        ]
    else:
        dimensions = all_dimensions

    filtered_questions = all_questions
    if topic_filter:
        filtered_questions = [q for q in filtered_questions if q.get("topic") == topic_filter]
    if dim_filter:
        filtered_questions = [q for q in filtered_questions if q.get("dimension") == dim_filter]

    return {
        "topics": all_topics,
        "all_topics": all_topics,
        "dimensions": dimensions,
        "all_dimensions": all_dimensions,
        "questions": filtered_questions,
        "all_questions": all_questions,
    }


def _compute_official_score(
    survey_name: str,
    scope_type: str,
    dimension: Optional[str] = None,
    topic: Optional[str] = None,
    question: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Calcula y valida el puntaje inicial oficial según la medición y el nivel de alcance,
    usando el promedio simple de las respuestas en Survey Response (escala 1-5).
    """
    no_score_msg = _(
        "No hay un resultado disponible para este elemento en la medición seleccionada. Elige otro alcance o verifica los resultados."
    )

    if not survey_name or not frappe.db.exists("qp_IQ_Survey", survey_name):
        return {
            "has_score": False,
            "initial_score": None,
            "scale_min": DEFAULT_SCALE_MIN,
            "scale_max": DEFAULT_SCALE_MAX,
            "scope_label": "",
            "dimension": "",
            "dimension_label": "",
            "topic": "",
            "topic_label": "",
            "question": "",
            "question_label": "",
            "message": no_score_msg,
        }

    effective_scope = (scope_type or "").strip() or "Medición"
    resolved_topic = (topic or "").strip()
    resolved_dim = (dimension or "").strip()
    resolved_question = (question or "").strip()

    if effective_scope in ("Tema", "Dimensión", "Pregunta") and resolved_topic:
        if not frappe.db.exists("qp_IQ_DemographicType", resolved_topic):
            return {
                "has_score": False,
                "initial_score": None,
                "scale_min": DEFAULT_SCALE_MIN,
                "scale_max": DEFAULT_SCALE_MAX,
                "scope_label": "",
                "dimension": resolved_dim,
                "dimension_label": "",
                "topic": resolved_topic,
                "topic_label": "",
                "question": resolved_question,
                "question_label": "",
                "message": no_score_msg,
            }

    if effective_scope == "Dimensión" and resolved_dim:
        if not frappe.db.exists("qp_IQ_DemographicType", resolved_dim):
            return {
                "has_score": False,
                "initial_score": None,
                "scale_min": DEFAULT_SCALE_MIN,
                "scale_max": DEFAULT_SCALE_MAX,
                "scope_label": "",
                "dimension": resolved_dim,
                "dimension_label": "",
                "topic": resolved_topic,
                "topic_label": "",
                "question": resolved_question,
                "question_label": "",
                "message": no_score_msg,
            }

    if effective_scope == "Pregunta" and resolved_question:
        q_fields = ["name", "qn_demographic", "qp_topic", "qn_statement"]
        has_status_col = frappe.db.has_column("qp_IQ_Question", "qn_status")
        if has_status_col:
            q_fields.append("qn_status")

        q_row = frappe.db.get_value(
            "qp_IQ_Question",
            resolved_question,
            q_fields,
            as_dict=True,
        )
        if not q_row or (has_status_col and q_row.get("qn_status") in ("Archivada", "Eliminada")):
            return {
                "has_score": False,
                "initial_score": None,
                "scale_min": DEFAULT_SCALE_MIN,
                "scale_max": DEFAULT_SCALE_MAX,
                "scope_label": "",
                "dimension": resolved_dim,
                "dimension_label": "",
                "topic": resolved_topic,
                "topic_label": "",
                "question": resolved_question,
                "question_label": "",
                "message": no_score_msg,
            }
        if not resolved_topic and q_row.get("qp_topic"):
            resolved_topic = (q_row.get("qp_topic") or "").strip()
        if not resolved_dim and q_row.get("qn_demographic"):
            resolved_dim = (q_row.get("qn_demographic") or "").strip()

    topic_label = (
        (frappe.db.get_value("qp_IQ_DemographicType", resolved_topic, "dt_title") or resolved_topic).strip()
        if resolved_topic
        else ""
    )
    dimension_label = (
        (frappe.db.get_value("qp_IQ_DemographicType", resolved_dim, "dt_title") or resolved_dim).strip()
        if resolved_dim
        else ""
    )
    question_label = (
        (frappe.db.get_value("qp_IQ_Question", resolved_question, "qn_statement") or resolved_question).strip()
        if resolved_question
        else ""
    )

    survey_label = frappe.db.get_value("qp_IQ_Survey", survey_name, "su_name") or survey_name or ""
    scope_label = _resolve_scope_display_label(
        origin_survey_name=survey_label,
        scope_type=effective_scope,
        dimension=resolved_dim or None,
        topic=resolved_topic or None,
        question=resolved_question or None,
    )

    avg_score = _calculate_survey_scope_average(
        survey_name=survey_name,
        scope_type=effective_scope,
        dimension=resolved_dim,
        dimension_label=dimension_label,
        topic=resolved_topic,
        topic_label=topic_label,
        question=resolved_question,
    )

    if avg_score is None:
        return {
            "has_score": False,
            "initial_score": None,
            "scale_min": DEFAULT_SCALE_MIN,
            "scale_max": DEFAULT_SCALE_MAX,
            "scope_label": scope_label,
            "dimension": resolved_dim,
            "dimension_label": dimension_label,
            "topic": resolved_topic,
            "topic_label": topic_label,
            "question": resolved_question,
            "question_label": question_label,
            "message": no_score_msg,
        }

    return {
        "has_score": True,
        "initial_score": flt(avg_score, 2),
        "scale_min": DEFAULT_SCALE_MIN,
        "scale_max": DEFAULT_SCALE_MAX,
        "scope_label": scope_label,
        "dimension": resolved_dim,
        "dimension_label": dimension_label,
        "topic": resolved_topic,
        "topic_label": topic_label,
        "question": resolved_question,
        "question_label": question_label,
        "message": "",
    }


# Endpoint AJAX para obtener el puntaje inicial del alcance seleccionado en el Wizard
@frappe.whitelist()
def get_scope_initial_score(
    survey_name: str,
    scope_type: str = "",
    dimension: Optional[str] = None,
    topic: Optional[str] = None,
    question: Optional[str] = None,
) -> Dict[str, Any]:
    company = _require_active_company()
    if not survey_name:
        return {
            "has_score": False,
            "initial_score": None,
            "scale_min": DEFAULT_SCALE_MIN,
            "scale_max": DEFAULT_SCALE_MAX,
            "scope_label": "",
            "message": "",
        }

    survey_owner = frappe.db.get_value("qp_IQ_Survey", survey_name, "su_owner")
    if survey_owner and survey_owner != company:
        frappe.throw(_("No tienes permisos sobre esta medición."), frappe.PermissionError)

    return _compute_official_score(
        survey_name=survey_name,
        scope_type=scope_type,
        dimension=dimension,
        topic=topic,
        question=question,
    )


# Recalcula contadores de tareas (total, finalizadas, pendientes, vencidas y % avance)
def _recalculate_plan_task_counters(doc) -> None:
    today = getdate(nowdate())
    tasks = doc.get("ap_tasks") or []
    total = len(tasks)
    completed = 0
    pending = 0
    overdue = 0

    for t in tasks:
        status = (t.get("apt_status") or "Pendiente").strip()
        due_date = t.get("apt_due_date")
        if status == "Finalizada":
            completed += 1
            if not t.get("apt_completed_on"):
                t.apt_completed_on = nowdate()
        else:
            pending += 1
            t.apt_completed_on = None
            if due_date:
                try:
                    if getdate(due_date) < today:
                        overdue += 1
                except Exception:
                    pass

    doc.ap_total_tasks = total
    doc.ap_completed_tasks = completed
    doc.ap_pending_tasks = pending
    doc.ap_overdue_tasks = overdue
    doc.ap_progress_pct = round((completed / total) * 100.0, 2) if total > 0 else 0.0


@frappe.whitelist()
def save_action_plan(payload: Any) -> Dict[str, Any]:
    """
    Crea o actualiza un plan en `qp_IQ_ActionPlan` y sus acciones en `qp_IQ_ActionPlanTask`.
    Soporta alcance opcional, meta opcional (cuantitativa o cualitativa) e indicador/apoyo en acciones.
    """
    company = _require_active_company()

    if isinstance(payload, str):
        data = json.loads(payload)
    elif isinstance(payload, dict):
        data = dict(payload)
    else:
        frappe.throw(_("Formato de datos inválido."))

    plan_id = (data.get("name") or "").strip()
    is_edit = bool(plan_id and frappe.db.exists("qp_IQ_ActionPlan", plan_id))

    if is_edit:
        doc = frappe.get_doc("qp_IQ_ActionPlan", plan_id)
        if doc.ap_company != company:
            frappe.throw(_("No tienes permisos para modificar este plan."), frappe.PermissionError)
    else:
        doc = frappe.new_doc("qp_IQ_ActionPlan")
        doc.ap_company = company
        doc.ap_status = "Borrador"
        doc.ap_goal_status = "Pendiente de evaluación"

    # Paso 1: Información General
    doc.ap_name = (data.get("ap_name") or "").strip()
    raw_category = (data.get("ap_category") or "").strip()
    cat_field = frappe.get_meta("qp_IQ_ActionPlan").get_field("ap_category")
    if cat_field and cat_field.fieldtype == "Select":
        doc.ap_category = _resolve_template_category_label(raw_category)
    else:
        doc.ap_category = _resolve_template_category_id(raw_category)
    doc.ap_priority = (data.get("ap_priority") or "Media").strip()
    doc.ap_responsible = (data.get("ap_responsible") or "").strip()
    doc.ap_start_date = data.get("ap_start_date")
    doc.ap_target_date = data.get("ap_target_date")
    doc.ap_objective = (data.get("ap_objective") or "").strip()
    doc.ap_description = (data.get("ap_description") or "").strip()

    if not doc.ap_name or not doc.ap_objective or not doc.ap_responsible or not doc.ap_category:
        frappe.throw(
            _("Completa los campos obligatorios de Información General (Nombre, Categoría, Objetivo y Responsable).")
        )

    valid_company_contacts = _get_company_contact_ids(company)
    if doc.ap_responsible not in valid_company_contacts:
        frappe.throw(_("El responsable seleccionado no pertenece a la empresa activa."), frappe.PermissionError)

    # Paso 2: Alcance (Tipo de alcance es opcional; si se elige, sigue Tema -> Dimensión -> Pregunta)
    doc.ap_origin_survey = (data.get("ap_origin_survey") or "").strip()
    doc.ap_scope_type = (data.get("ap_scope_type") or "").strip() or None
    doc.ap_topic = (data.get("ap_topic") or "").strip() or None
    doc.ap_dimension = (data.get("ap_dimension") or "").strip() or None
    doc.ap_question = (data.get("ap_question") or "").strip() or None

    if not doc.ap_origin_survey:
        frappe.throw(_("Selecciona la medición de origen."))

    if doc.ap_scope_type in ("Tema", "Dimensión", "Pregunta") and not doc.ap_topic:
        frappe.throw(_("Selecciona el tema del alcance."))

    if doc.ap_scope_type == "Dimensión" and not doc.ap_dimension:
        frappe.throw(_("Selecciona la dimensión del alcance."))

    if doc.ap_scope_type == "Pregunta":
        if not doc.ap_question:
            frappe.throw(_("Selecciona la pregunta del alcance."))
        q_meta = frappe.db.get_value(
            "qp_IQ_Question", doc.ap_question, ["qp_topic", "qn_demographic"], as_dict=True
        ) or {}
        if not doc.ap_topic and q_meta.get("qp_topic"):
            doc.ap_topic = q_meta.get("qp_topic")
        if not doc.ap_dimension and q_meta.get("qn_demographic"):
            doc.ap_dimension = q_meta.get("qn_demographic")

    survey_label = frappe.db.get_value("qp_IQ_Survey", doc.ap_origin_survey, "su_name") or doc.ap_origin_survey
    doc.ap_scope_label = _resolve_scope_display_label(
        origin_survey_name=survey_label,
        scope_type=doc.ap_scope_type or "Medición",
        dimension=doc.ap_dimension,
        topic=doc.ap_topic,
        question=doc.ap_question,
    )

    # Paso 3: Meta (Opcional; puede ser Cuantitativa o Cualitativa)
    goal_type = (data.get("ap_goal_type") or "").strip()
    qualitative_goal = (data.get("ap_qualitative_goal") or "").strip()

    score_check = _compute_official_score(
        survey_name=doc.ap_origin_survey,
        scope_type=doc.ap_scope_type or "Medición",
        dimension=doc.ap_dimension,
        topic=doc.ap_topic,
        question=doc.ap_question,
    )

    scale_min = flt(
        score_check.get("scale_min") if score_check.get("scale_min") is not None else DEFAULT_SCALE_MIN, 2
    )
    scale_max = flt(
        score_check.get("scale_max") if score_check.get("scale_max") is not None else DEFAULT_SCALE_MAX, 2
    )

    if goal_type == "Cuantitativa":
        if not score_check.get("has_score"):
            frappe.throw(
                score_check.get("message")
                or _("No hay un resultado numérico disponible para definir una meta cuantitativa en este alcance.")
            )
        initial_score = flt(score_check.get("initial_score"), 2)
        target_score = flt(data.get("ap_target_score"), 2)
        if target_score < scale_min or target_score > scale_max:
            frappe.throw(_("El puntaje objetivo debe estar entre {0} y {1}.").format(scale_min, scale_max))

        doc.ap_scale_min = scale_min
        doc.ap_scale_max = scale_max
        doc.ap_initial_score = initial_score
        doc.ap_target_score = target_score
        doc.ap_expected_increment = flt(target_score - initial_score, 2)
    elif goal_type == "Cualitativa":
        if not qualitative_goal:
            frappe.throw(_("Describe la meta cualitativa o selecciona 'Sin meta'."))
        doc.ap_scale_min = scale_min
        doc.ap_scale_max = scale_max
        doc.ap_initial_score = flt(score_check.get("initial_score"), 2) if score_check.get("has_score") else 0.0
        doc.ap_target_score = 0.0
        doc.ap_expected_increment = 0.0
    else:
        # Sin meta definida (opcional)
        doc.ap_scale_min = scale_min
        doc.ap_scale_max = scale_max
        doc.ap_initial_score = flt(score_check.get("initial_score"), 2) if score_check.get("has_score") else 0.0
        doc.ap_target_score = 0.0
        doc.ap_expected_increment = 0.0

    if frappe.db.has_column("qp_IQ_ActionPlan", "ap_goal_type"):
        doc.ap_goal_type = goal_type or None
    if frappe.db.has_column("qp_IQ_ActionPlan", "ap_qualitative_goal"):
        doc.ap_qualitative_goal = qualitative_goal if goal_type == "Cualitativa" else None

    if data.get("ap_expected_eval_date"):
        doc.ap_expected_eval_date = data.get("ap_expected_eval_date")

    # Paso 4: Acciones (incluye indicador/resultado esperado y apoyo/recurso requerido)
    valid_task_statuses = _get_action_plan_catalog_values("AP_TASK_STATUS", STANDARD_TASK_STATUSES)
    has_expected_result = frappe.db.has_column("qp_IQ_ActionPlanTask", "apt_expected_result")
    has_required_support = frappe.db.has_column("qp_IQ_ActionPlanTask", "apt_required_support")

    tasks_input = data.get("tasks") or []
    doc.set("ap_tasks", [])
    for idx, t in enumerate(tasks_input, start=1):
        title = (t.get("apt_title") or "").strip()
        resp = (t.get("apt_responsible") or "").strip()
        due_date = (t.get("apt_due_date") or "").strip()
        status = (t.get("apt_status") or "").strip()

        if not title and not resp and not due_date:
            continue

        if not title or not resp or not due_date or not status:
            frappe.throw(
                _("La acción #{0} debe incluir nombre, responsable, fecha compromiso y estado.").format(idx)
            )

        if resp not in valid_company_contacts:
            frappe.throw(_("El responsable de la acción '{0}' no pertenece a la empresa activa.").format(title))

        row_payload: Dict[str, Any] = {
            "apt_title": title,
            "apt_responsible": resp,
            "apt_due_date": due_date,
            "apt_status": status if status in valid_task_statuses else (valid_task_statuses[0] if valid_task_statuses else "Pendiente"),
            "apt_description": (t.get("apt_description") or "").strip(),
        }
        if has_expected_result:
            row_payload["apt_expected_result"] = (t.get("apt_expected_result") or "").strip()
        if has_required_support:
            row_payload["apt_required_support"] = (t.get("apt_required_support") or "").strip()

        doc.append("ap_tasks", row_payload)

    if is_edit:
        requested_status = (data.get("ap_status") or doc.ap_status or "Borrador").strip()
        if requested_status == "En ejecución" and len(doc.get("ap_tasks") or []) == 0:
            frappe.throw(_("Agrega al menos una acción para iniciar el plan."))
        doc.ap_status = requested_status
    else:
        doc.ap_status = "Borrador"

    _recalculate_plan_task_counters(doc)

    if is_edit:
        doc.save(ignore_permissions=True)
    else:
        doc.insert(ignore_permissions=True)
    frappe.db.commit()

    return {
        "name": doc.name,
        "ap_name": doc.ap_name,
        "status": doc.ap_status,
        "dashboard": _fetch_dashboard_data(company=company, filters={}),
    }


# Obtiene los comentarios nativos de Frappe asociados a una lista de tareas (en una sola consulta)
def _get_tasks_comments_map(task_names: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    comments_map: Dict[str, List[Dict[str, Any]]] = {}
    if not task_names:
        return comments_map

    rows = frappe.db.sql(
        """
        SELECT
            name,
            reference_name,
            content,
            COALESCE(NULLIF(TRIM(comment_by), ''), owner) AS author,
            creation
        FROM `tabComment`
        WHERE reference_doctype = 'qp_IQ_ActionPlanTask'
          AND reference_name IN %(task_names)s
          AND comment_type = 'Comment'
        ORDER BY creation ASC
        """,
        {"task_names": tuple(task_names)},
        as_dict=True,
    )

    for r in rows:
        t_name = r.get("reference_name")
        if not t_name:
            continue
        comments_map.setdefault(t_name, []).append(
            {
                "name": r.get("name"),
                "author": r.get("author") or "Usuario",
                "content": (r.get("content") or "").strip(),
                "creation_formatted": format_datetime(r.get("creation"), "dd MMM yyyy HH:mm")
                if r.get("creation")
                else "",
            }
        )
    return comments_map


# Obtiene el detalle completo de un plan, sus tareas (con notas/comentarios) y las mediciones compatibles
@frappe.whitelist()
def get_action_plan_detail(name: str) -> Dict[str, Any]:
    company = _require_active_company()
    if not name or not frappe.db.exists("qp_IQ_ActionPlan", name):
        frappe.throw(_("El plan de acción solicitado no existe."), frappe.DoesNotExistError)

    doc = frappe.get_doc("qp_IQ_ActionPlan", name)
    if doc.ap_company != company:
        frappe.throw(_("No tienes permisos para consultar este plan."), frappe.PermissionError)

    contacts_map = {c["id"]: c["label"] for c in _get_company_contacts(company)}
    origin_survey_name = (
        frappe.db.get_value("qp_IQ_Survey", doc.ap_origin_survey, "su_name") or doc.ap_origin_survey
    )
    comparison_survey_name = (
        frappe.db.get_value("qp_IQ_Survey", doc.ap_comparison_survey, "su_name")
        if doc.ap_comparison_survey
        else ""
    )

    category_name = _resolve_template_category_label(doc.ap_category)
    dimension_label = (
        (frappe.db.get_value("qp_IQ_DemographicType", doc.ap_dimension, "dt_title") or doc.ap_dimension).strip()
        if doc.ap_dimension
        else ""
    )
    topic_label = (
        (frappe.db.get_value("qp_IQ_DemographicType", doc.ap_topic, "dt_title") or doc.ap_topic).strip()
        if doc.ap_topic
        else ""
    )
    question_label = (
        (frappe.db.get_value("qp_IQ_Question", doc.ap_question, "qn_statement") or doc.ap_question).strip()
        if doc.ap_question
        else ""
    )

    scope_display = _resolve_scope_display_label(
        origin_survey_name=origin_survey_name,
        scope_type=doc.ap_scope_type or "Medición",
        dimension=doc.ap_dimension,
        topic=doc.ap_topic,
        question=doc.ap_question,
    )

    task_rows = doc.get("ap_tasks") or []
    task_names = [row.name for row in task_rows if row.name]
    comments_map = _get_tasks_comments_map(task_names)

    tasks_list = []
    today = getdate(nowdate())
    for row in task_rows:
        is_overdue = False
        if row.apt_due_date and row.apt_status != "Finalizada":
            try:
                is_overdue = getdate(row.apt_due_date) < today
            except Exception:
                is_overdue = False
        tasks_list.append(
            {
                "name": row.name,
                "apt_title": row.apt_title,
                "apt_expected_result": (row.get("apt_expected_result") or "").strip(),
                "apt_required_support": (row.get("apt_required_support") or "").strip(),
                "apt_responsible": row.apt_responsible,
                "responsible_name": contacts_map.get(row.apt_responsible, row.apt_responsible),
                "apt_due_date": str(row.apt_due_date or ""),
                "apt_due_date_formatted": formatdate(row.apt_due_date, "dd MMM yyyy") if row.apt_due_date else "-",
                "apt_status": row.apt_status,
                "apt_description": row.apt_description or "",
                "apt_completed_on": str(row.apt_completed_on or ""),
                "is_overdue": is_overdue,
                "comments": comments_map.get(row.name, []),
            }
        )

    compatible_surveys = [
        s for s in _get_company_finalized_surveys(company) if s["id"] != doc.ap_origin_survey
    ]

    # Determinamos el tipo de meta efectivo (compatible con planes creados antes del ajuste)
    goal_type = (doc.get("ap_goal_type") or "").strip()
    qualitative_goal = (doc.get("ap_qualitative_goal") or "").strip()
    if not goal_type:
        if qualitative_goal:
            goal_type = "Cualitativa"
        elif flt(doc.ap_target_score) > 0:
            goal_type = "Cuantitativa"

    return {
        "plan": {
            "name": doc.name,
            "ap_name": doc.ap_name,
            "ap_company": doc.ap_company,
            "ap_category": doc.ap_category,
            "category_name": category_name,
            "ap_priority": doc.ap_priority,
            "ap_status": doc.ap_status,
            "ap_responsible": doc.ap_responsible,
            "responsible_name": contacts_map.get(doc.ap_responsible, doc.ap_responsible),
            "ap_start_date": str(doc.ap_start_date or ""),
            "ap_start_date_formatted": formatdate(doc.ap_start_date, "dd MMM yyyy") if doc.ap_start_date else "-",
            "ap_target_date": str(doc.ap_target_date or ""),
            "ap_target_date_formatted": formatdate(doc.ap_target_date, "dd MMM yyyy") if doc.ap_target_date else "-",
            "ap_objective": doc.ap_objective or "",
            "ap_description": doc.ap_description or "",
            "ap_origin_survey": doc.ap_origin_survey,
            "origin_survey_name": origin_survey_name,
            "ap_scope_type": doc.ap_scope_type or "",
            "ap_dimension": doc.ap_dimension or "",
            "dimension_label": dimension_label,
            "ap_topic": doc.ap_topic or "",
            "topic_label": topic_label,
            "ap_question": doc.ap_question or "",
            "question_label": question_label,
            "ap_scope_label": scope_display,
            "ap_goal_type": goal_type,
            "ap_qualitative_goal": qualitative_goal,
            "ap_initial_score": flt(doc.ap_initial_score, 2),
            "ap_target_score": flt(doc.ap_target_score, 2),
            "ap_expected_increment": flt(doc.ap_expected_increment, 2),
            "ap_expected_eval_date": str(doc.ap_expected_eval_date or ""),
            "ap_scale_min": flt(
                doc.ap_scale_min if doc.ap_scale_min is not None else DEFAULT_SCALE_MIN, 2
            ),
            "ap_scale_max": flt(
                doc.ap_scale_max if doc.ap_scale_max is not None else DEFAULT_SCALE_MAX, 2
            ),
            "ap_total_tasks": cint(doc.ap_total_tasks),
            "ap_completed_tasks": cint(doc.ap_completed_tasks),
            "ap_pending_tasks": cint(doc.ap_pending_tasks),
            "ap_overdue_tasks": cint(doc.ap_overdue_tasks),
            "ap_progress_pct": flt(doc.ap_progress_pct, 1),
            "ap_goal_status": doc.ap_goal_status,
            "ap_comparison_survey": doc.ap_comparison_survey or "",
            "comparison_survey_name": comparison_survey_name or "",
            "ap_posterior_score": flt(doc.ap_posterior_score, 2) if doc.ap_posterior_score is not None else None,
            "ap_observed_variation": flt(doc.ap_observed_variation, 2) if doc.ap_observed_variation is not None else None,
            "ap_goal_difference": flt(doc.ap_goal_difference, 2) if doc.ap_goal_difference is not None else None,
            "ap_goal_achievement_pct": flt(doc.ap_goal_achievement_pct, 1) if doc.ap_goal_achievement_pct is not None else None,
            "ap_evaluated_on": str(doc.ap_evaluated_on or ""),
            "tasks": tasks_list,
        },
        "compatible_surveys": compatible_surveys,
    }


# Agrega una nota o comentario a una acción específica usando el DocType nativo Comment de Frappe
@frappe.whitelist()
def add_task_comment(plan_name: str, task_name: str, comment_text: str) -> Dict[str, Any]:
    company = _require_active_company()
    doc = frappe.get_doc("qp_IQ_ActionPlan", plan_name)
    if doc.ap_company != company:
        frappe.throw(_("No tienes permisos sobre este plan."), frappe.PermissionError)

    clean_text = (comment_text or "").strip()
    if not clean_text:
        frappe.throw(_("Escribe una nota o comentario antes de guardar."))

    task_exists = any(row.name == task_name for row in (doc.get("ap_tasks") or []))
    if not task_exists:
        frappe.throw(_("No se encontró la acción indicada en este plan."))

    author_name = (
        frappe.db.get_value("User", frappe.session.user, "full_name") or frappe.session.user
    )

    comment_doc = frappe.get_doc(
        {
            "doctype": "Comment",
            "comment_type": "Comment",
            "reference_doctype": "qp_IQ_ActionPlanTask",
            "reference_name": task_name,
            "comment_email": frappe.session.user,
            "comment_by": author_name,
            "content": clean_text,
        }
    )
    comment_doc.insert(ignore_permissions=True)
    frappe.db.commit()

    return get_action_plan_detail(plan_name)


# Actualiza el estado de una tarea individual y recalcula el avance del plan
@frappe.whitelist()
def update_task_status(plan_name: str, task_name: str, new_status: str) -> Dict[str, Any]:
    company = _require_active_company()
    doc = frappe.get_doc("qp_IQ_ActionPlan", plan_name)
    if doc.ap_company != company:
        frappe.throw(_("No tienes permisos sobre este plan."), frappe.PermissionError)

    if doc.ap_status in ("Finalizado", "Cancelado"):
        frappe.throw(_("Los planes Finalizados o Cancelados no permiten editar acciones de forma ordinaria."))

    valid_task_statuses = _get_action_plan_catalog_values("AP_TASK_STATUS", STANDARD_TASK_STATUSES)
    if new_status not in valid_task_statuses:
        frappe.throw(_("Estado de acción no válido."))

    updated = False
    for row in doc.get("ap_tasks") or []:
        if row.name == task_name:
            row.apt_status = new_status
            updated = True
            break

    if not updated:
        frappe.throw(_("No se encontró la acción indicada."))

    _recalculate_plan_task_counters(doc)
    doc.save(ignore_permissions=True)
    frappe.db.commit()

    return get_action_plan_detail(plan_name)


# Cambia el estado operativo del plan validando RN-08
@frappe.whitelist()
def update_plan_status(plan_name: str, new_status: str) -> Dict[str, Any]:
    company = _require_active_company()
    doc = frappe.get_doc("qp_IQ_ActionPlan", plan_name)
    if doc.ap_company != company:
        frappe.throw(_("No tienes permisos sobre este plan."), frappe.PermissionError)

    valid_plan_statuses = _get_action_plan_catalog_values("AP_STATUS", STANDARD_PLAN_STATUSES)
    if new_status not in valid_plan_statuses:
        frappe.throw(_("Estado de plan no válido."))

    if new_status == "En ejecución" and len(doc.get("ap_tasks") or []) == 0:
        frappe.throw(_("Agrega al menos una acción para iniciar el plan."))

    doc.ap_status = new_status
    _recalculate_plan_task_counters(doc)
    doc.save(ignore_permissions=True)
    frappe.db.commit()

    return get_action_plan_detail(plan_name)


@frappe.whitelist()
def evaluate_plan_impact(plan_name: str, comparison_survey: str) -> Dict[str, Any]:
    """
    Compara el plan con una medición posterior compatible de la misma empresa
    y calcula variación observada, diferencia frente a meta y estado de meta.
    """
    company = _require_active_company()
    doc = frappe.get_doc("qp_IQ_ActionPlan", plan_name)
    if doc.ap_company != company:
        frappe.throw(_("No tienes permisos sobre este plan."), frappe.PermissionError)

    if not comparison_survey:
        frappe.throw(_("Aún no hay una medición compatible disponible para evaluar la meta."))

    survey_owner = frappe.db.get_value("qp_IQ_Survey", comparison_survey, "su_owner")
    if survey_owner and survey_owner != company:
        frappe.throw(_("La medición seleccionada no pertenece a la empresa activa."), frappe.PermissionError)

    score_info = _compute_official_score(
        survey_name=comparison_survey,
        scope_type=doc.ap_scope_type or "Medición",
        dimension=doc.ap_dimension,
        topic=doc.ap_topic,
        question=doc.ap_question,
    )
    if not score_info.get("has_score"):
        frappe.throw(
            score_info.get("message")
            or _("No hay un resultado disponible para este elemento en la medición seleccionada.")
        )

    posterior_score = flt(score_info.get("initial_score"), 2)
    initial_score = flt(doc.ap_initial_score, 2)
    target_score = flt(doc.ap_target_score, 2)

    observed_variation = flt(posterior_score - initial_score, 2)
    goal_difference = flt(posterior_score - target_score, 2)

    denom = flt(target_score - initial_score, 2)
    if abs(denom) > 1e-6:
        achievement_pct = round(((posterior_score - initial_score) / denom) * 100.0, 1)
    else:
        achievement_pct = 100.0 if posterior_score >= target_score else 0.0

    if posterior_score >= target_score:
        goal_status = "Meta alcanzada"
    elif posterior_score > initial_score:
        goal_status = "Meta parcialmente alcanzada"
    else:
        goal_status = "Meta no alcanzada"

    doc.ap_comparison_survey = comparison_survey
    doc.ap_posterior_score = posterior_score
    doc.ap_observed_variation = observed_variation
    doc.ap_goal_difference = goal_difference
    doc.ap_goal_achievement_pct = max(0.0, achievement_pct)
    doc.ap_goal_status = goal_status
    doc.ap_evaluated_on = now_datetime()

    doc.save(ignore_permissions=True)
    frappe.db.commit()

    return get_action_plan_detail(plan_name)