import frappe
import json
import re
import unicodedata
import base64
import openpyxl
from openpyxl.worksheet.datavalidation import DataValidation
from io import BytesIO
from frappe import _
from frappe.utils import md_to_html
import re
import jwt
from time import time
from email.utils import formataddr
from liseniq.utils.constants import WEB_FORM_CLIENT_SCRIPT, WEB_FORM_CUSTOM_CSS, get_legal_modals_html
from liseniq.utils.api_survey import generate_public_link_for_survey, _get_jwt_secret, generate_default_welcome_markdown
from liseniq.utils.login_util import global_website_context, get_current_active_company
from liseniq.tasks import _get_invitation_html, _get_notification_sender_name

def _normalize_demographic_title(text):
    """
    Normaliza el título de un Tema o Dimensión para comparaciones insensibles a:
    - Mayúsculas y minúsculas
    - Acentos, tildes y diéresis (NFKD)
    - Caracteres especiales, signos de puntuación y espacios múltiples
    """
    if not text:
        return ""
    text_str = str(text).strip()
    no_accents = "".join(
        c for c in unicodedata.normalize("NFKD", text_str)
        if unicodedata.category(c) != "Mn"
    )
    cleaned = re.sub(r"[^a-z0-9]+", " ", no_accents.lower()).strip()
    return cleaned or text_str.lower()


def _get_or_create_demographic_type(raw_value, object_type, user_company=None):
    """
    Valida si ya existe un Tema o Dimensión en qp_IQ_DemographicType (dt_title)
    indiferentemente de la compañía creadora (dt_creator_company), ignorando
    acentos, mayúsculas/minúsculas y caracteres especiales.
    Si existe, retorna su 'name'; si no existe, lo crea sin compañía asociada
    (compartido entre empresas) y retorna el nuevo 'name'.
    """
    if not raw_value or not str(raw_value).strip():
        return None

    clean_raw = str(raw_value).strip()
    norm_obj_type = _normalize_demographic_title(object_type)
    allowed_norm_types = ("dimension", "pregunta") if norm_obj_type == "dimension" else (norm_obj_type,)

    # Si el valor recibido es un ID (name) existente de qp_IQ_DemographicType, resolver su dt_title
    by_id = frappe.db.sql(
        """
        SELECT name, dt_title, dt_object_type
        FROM `tabqp_IQ_DemographicType`
        WHERE name = %s
        LIMIT 1
        """,
        (clean_raw,),
        as_dict=True
    )
    if by_id and _normalize_demographic_title(by_id[0].get("dt_object_type")) in allowed_norm_types:
        if by_id[0].get("dt_title"):
            clean_raw = by_id[0].get("dt_title").strip()
        else:
            return by_id[0].name

    normalized_target = _normalize_demographic_title(clean_raw)
    if not normalized_target:
        return None

    # Consultar todos los registros sin filtrar por compañía ni depender de colación en dt_object_type
    candidates = frappe.db.sql(
        """
        SELECT name, dt_title, dt_object_type
        FROM `tabqp_IQ_DemographicType`
        WHERE dt_title IS NOT NULL
          AND dt_title != ''
        ORDER BY creation ASC
        """,
        as_dict=True
    )

    # Priorizar coincidencia exacta de tipo ('dimension' o 'tema') sobre 'pregunta'
    candidates.sort(
        key=lambda r: 0 if _normalize_demographic_title(r.get("dt_object_type")) == norm_obj_type else 1
    )

    for rec in candidates:
        rec_type_norm = _normalize_demographic_title(rec.get("dt_object_type"))
        if rec_type_norm in allowed_norm_types:
            if _normalize_demographic_title(rec.get("dt_title")) == normalized_target:
                return rec.name

    # Si no existe coincidencia normalizada, crear el nuevo registro compartido (sin dt_creator_company para Dimension/Tema)
    new_doc = frappe.new_doc("qp_IQ_DemographicType")
    new_doc.dt_title = clean_raw
    new_doc.dt_object_type = object_type
    if norm_obj_type not in ("dimension", "tema") and user_company:
        new_doc.dt_creator_company = user_company
    new_doc.insert(ignore_permissions=True)
    return new_doc.name

def get_context(context):

    if frappe.session.user == "Guest":
        frappe.throw(_("Cliente aún no ha sido registrado. Por favor comunique al Administrador."), frappe.PermissionError)

    context = global_website_context(context)

    # Configuración base de la página
    context.no_cache = 1
    context.page_title = _("Crear Medición")
    context.no_breadcrumbs = True
    context.is_navbar_custom = True

    measurement_name = frappe.request.args.get('name')
    context.is_edit_mode = bool(measurement_name)
    context.page_title = _("Editar Medición") if context.is_edit_mode else _("Crear Medición")
    context.measurement_data_json = "null"

    # Obtener compañía activa del usuario
    user_company = get_current_active_company()

    # Preparar roles de liderazgo
    try:
        catalog = frappe.db.get_value("qp_IQ_Catalog", {"ca_mnemonico": "measurement_roles"}, "name")
        if catalog:
            context.leadership_roles = frappe.get_all(
                "qp_IQ_CatalogOptions",
                filters={"co_catalog": catalog, "co_is_active": 1},
                fields=["name", "co_label"],
                order_by="co_sort_order asc"
            )
        else:
            context.leadership_roles = []
    except Exception:
        context.leadership_roles = []

    if context.is_edit_mode:
        try:
            doc = frappe.get_doc("qp_IQ_Survey", measurement_name)
            
            # Construir preguntas
            questions = []
            for q_link in (doc.su_questions or []):
                q_doc = frappe.get_doc("qp_IQ_Question", q_link.sq_question)
                
                t_data = frappe.db.get_value("qp_IQ_QuestionType", q_doc.qn_type, ["qnt_type_name", "qnt_mnemonico"], as_dict=True) if q_doc.qn_type else None
                type_name = t_data.qnt_type_name if t_data else "No definido"

                demo_title = frappe.db.get_value("qp_IQ_DemographicType", q_doc.qn_demographic, "dt_title") if q_doc.qn_demographic else None
                topic_title = frappe.db.get_value("qp_IQ_DemographicType", q_doc.qp_topic, "dt_title") if q_doc.get("qp_topic") else None
                
                options = [opt.qo_option_text for opt in (q_doc.qn_response_options or [])]
                questions.append({
                    "id": q_doc.name,
                    "text": q_doc.qn_statement,
                    "type": q_doc.qn_type,
                    "typeName": type_name,
                    "demographic": demo_title,
                    "qp_topic": q_doc.get("qp_topic"),
                    "qp_topic_title": topic_title,
                    "culture": topic_title,
                    "options": options,
                    "nps_min": q_doc.qn_nps_min,
                    "nps_max": q_doc.qn_nps_max,
                    "qp_others": q_doc.get("qp_others", 0),
                    "qp_none_above": q_doc.get("qp_none_above", 0),
                    "qn_optional": q_doc.get("qn_optional", 0),
                    "qp_dont_know": q_doc.get("qp_dont_know", 0),
                    "qp_dont_know_scope": q_doc.get("qp_dont_know_scope") or "Pares"
                })

            # Datos de participantes
            recipients_count = frappe.db.count("qp_IQ_SurveyRecipient", {"sr_survey": doc.name})
            
            if doc.su_custom_generate_public_link and recipients_count == 0 and doc.su_is_anonymous:
                 survey_type = "anonymous_link"
            else:
                 survey_type = "selected" if recipients_count > 0 else "all"
                 
            response_type = "anonymous" if doc.su_is_anonymous else "identified"

            status_name = ""
            if doc.su_status:
                status_name = frappe.db.get_value("qp_IQ_SurveyStatus", doc.su_status, "se_status") or ""

            measurement_data = {
                "name": doc.su_name,
                "status": status_name,
                "isLeadership": doc.get("su_is_leadership", 0),
                "startDate": doc.su_start_date,
                "endDate": doc.su_end_date,
                "timezone": doc.su_timezone,
                "reminders": {
                    "send": True if doc.su_send_reminders else False,
                    "frequency": doc.su_reminder_frequency,
                    "max": doc.su_reminder_max
                },
                "su_invitation_subject": doc.su_invitation_subject,
                "su_invitation_body": doc.su_invitation_body,
                "su_reminder_subject": doc.su_reminder_subject,
                "su_reminder_body": doc.su_reminder_body,
                "su_term_subject": doc.su_term_subject,
                "su_term_body": doc.su_term_body,
                "su_default_notif": doc.su_default_notif,
                "su_default_welcome": doc.su_default_welcome,
                "questions": questions,
            }

            if doc.get("su_is_leadership"):
                networks_dict = {}
                if recipients_count > 0:
                    recipients = frappe.get_all("qp_IQ_SurveyRecipient", filters={"sr_survey": doc.name}, fields=["name", "sr_contact", "sr_evaluating_to", "sr_evaluation_role"])
                    
                    contact_ids = list(set([r.sr_contact for r in recipients if r.sr_contact] + [r.sr_evaluating_to for r in recipients if r.sr_evaluating_to]))
                    contact_map = {}
                    if contact_ids:
                        contacts_data = frappe.get_all("Contact", filters={"name": ["in", contact_ids]}, fields=["name", "first_name", "last_name"])
                        for c in contacts_data:
                            contact_map[c.name] = f"{(c.first_name or '').strip()} {(c.last_name or '').strip()}".strip()

                    for r in recipients:
                        leader_id = r.sr_contact
                        evaluator_id = r.sr_evaluating_to
                        
                        # Fallback por seguridad
                        if not evaluator_id:
                            evaluator_id = leader_id

                        if leader_id not in networks_dict:
                            networks_dict[leader_id] = {
                                "leader": {"id": leader_id, "name_display": contact_map.get(leader_id, leader_id)},
                                "evaluators": []
                            }
                        
                        is_auto = (leader_id == evaluator_id)
                        role_label = r.sr_evaluation_role if r.sr_evaluation_role else ("Autoevaluación" if is_auto else "")
                        
                        networks_dict[leader_id]["evaluators"].append({
                            "id": evaluator_id,
                            "name": contact_map.get(evaluator_id, evaluator_id),
                            "role": role_label,
                            "role_id": r.sr_evaluation_role, 
                            "isAuto": is_auto
                        })
                measurement_data["leadershipNetwork"] = list(networks_dict.values())
            else:
                contacts_headers = ["Nombre"]
                contacts_list = []
                if recipients_count > 0:
                    recipient_rows = frappe.get_all("qp_IQ_SurveyRecipient", filters={"sr_survey": doc.name}, fields=["sr_contact"])
                    contact_names = [r.sr_contact for r in recipient_rows if r.sr_contact]
                    if contact_names:
                        contact_docs = frappe.get_all("Contact", filters={"name": ["in", contact_names]}, fields=["name", "first_name", "last_name"])
                        for c in contact_docs:
                            contacts_list.append({
                                "name": c.name,
                                "Nombre": f"{(c.first_name or '').strip()} {(c.last_name or '').strip()}".strip()
                            })
                measurement_data["contacts"] = {
                    "surveyType": survey_type,
                    "responseType": response_type,
                    "contactCount": recipients_count,
                    "headers": contacts_headers,
                    "list": contacts_list
                }

            context.measurement_data_json = frappe.as_json(measurement_data)
        except Exception as e:
            frappe.log_error(f"Error cargando medición para editar: {e}", "new_measurement.get_context")
            frappe.throw(_("Medición no encontrada."), frappe.DoesNotExistError)

    try:
        demo_filters = {"dt_object_type": "Contacto"}
        if user_company:
            demo_filters["dt_creator_company"] = user_company
            
        context.contact_demographics = frappe.get_all(
            "qp_IQ_DemographicType",
            filters=demo_filters,
            fields=["name", "dt_title"],
            order_by="dt_title"
        )
    except frappe.DoesNotExistError:
        context.contact_demographics = []

    try:
        context.question_types = frappe.get_all(
            "qp_IQ_QuestionType",
            filters={
                "qnt_mnemonico": ["in", ["text_area", "text_short", "check_group", "scale_likert", "scale_emoji", "score_nps", "radio_group"]]
            },
            fields=["name", "qnt_type_name", "qnt_mnemonico"],
            order_by="qnt_type_name"
        )
    except frappe.DoesNotExistError:
        context.question_types = []

    try:
        meta = frappe.get_meta("qp_IQ_Survey")
        timezone_field = meta.get_field("su_timezone")
        if timezone_field and timezone_field.options:
            context.timezones = timezone_field.options.split('\n')
        else:
            context.timezones = []
    except frappe.DoesNotExistError:
        context.timezones = []

    template_name = frappe.request.args.get('template')
    template_is_leadership = False
    if template_name:
        try:
            # Identificar si la plantilla corresponde a Liderazgo
            cat_id = frappe.db.get_value("qp_IQ_Template", template_name, "tp_category")
            if cat_id:
                cat_name = frappe.db.get_value("qp_IQ_TemplateCategory", cat_id, "qnc_category")
                if cat_name == "Liderazgo":
                    template_is_leadership = True

            questions = frappe.call(
                'liseniq.www.iq-templates.index.get_questions_from_template',
                template_name=template_name
            )
            context.preloaded_questions_json = frappe.as_json(questions)
        except Exception as e:
            frappe.log_error(f"No se pudieron cargar las preguntas de la plantilla {template_name}: {e}", "Error en new_measurement.py")
            context.preloaded_questions_json = "[]"
    
    context.template_is_leadership = template_is_leadership
    context.template_name = template_name or None
    if template_name:
        frappe.cache().set_value(f"measurement_template:{frappe.session.user}", template_name)
        frappe.local.template_name = template_name

    context.update({
        "is_navbar_custom": True,
        "no_cache": 1
    })

    return context

@frappe.whitelist()
def search_company_contacts(search_term=""):
    user_company = get_current_active_company()
    
    params = {}
    company_filter = ""
    
    if user_company:
        company_filter = "AND c.custom_company = %(company)s"
        params["company"] = user_company
        
    search_filter = ""
    if search_term:
        search_filter = """
            AND (
                c.first_name LIKE %(st)s OR 
                c.last_name LIKE %(st)s OR 
                CONCAT(IFNULL(c.first_name, ''), ' ', IFNULL(c.last_name, '')) LIKE %(st)s OR
                c.custom_document_number LIKE %(st)s OR
                ce.email_id LIKE %(st)s
            )
        """
        params["st"] = f"%{search_term}%"
        
    query = f"""
        SELECT DISTINCT
            c.name, c.first_name, c.last_name, c.custom_document_number, ce.email_id
        FROM
            `tabContact` c
        LEFT JOIN
            `tabContact Email` ce ON ce.parent = c.name AND ce.parenttype = 'Contact' AND ce.is_primary = 1
        WHERE
            c.status IN ('Enabled', 'Passive')
            AND c.custom_is_liseniq_contact = 1
            AND c.custom_is_deleted = 0
            AND c.custom_status != 'Inactivo'
            {company_filter}
            {search_filter}
        LIMIT 50
    """
    
    contacts = frappe.db.sql(query, params, as_dict=True)
    
    res = []
    for c in contacts:
        full_name = f"{c.first_name or ''} {c.last_name or ''}".strip()
        res.append({
            "name": c.name, 
            "full_name": full_name, 
            "email": c.email_id or "",
            "dni": c.custom_document_number or ""
        })
        
    return res

@frappe.whitelist()
def check_measurement_name(name, exclude_doc=None, only_open=False):
    user_company = get_current_active_company()
    if not user_company:
        exists = frappe.db.exists("qp_IQ_Survey", {"su_name": name})
        return {"exists": bool(exists)}

    conditions = [
        ["qp_IQ_Survey", "su_owner", "=", user_company],
        ["qp_IQ_Survey", "su_name", "=", name],
    ]
    if exclude_doc:
        conditions.append(["qp_IQ_Survey", "name", "!=", exclude_doc])

    if only_open:
        open_status_docs = frappe.get_all(
            "qp_IQ_SurveyStatus",
            filters={"se_status": ["in", ["Programada", "En Progreso", "Borrador"]]},
            fields=["name"]
        )
        open_status_ids = [d.name for d in open_status_docs]
        if open_status_ids:
            conditions.append(["qp_IQ_Survey", "su_status", "in", open_status_ids])

    rows = frappe.get_all("qp_IQ_Survey", filters=conditions, fields=["name"], limit_page_length=1)
    return {"exists": bool(rows)}

@frappe.whitelist()
def get_demographic_values_for_contacts(demographic_type):
    if not demographic_type:
        return frappe._dict({"values": [], "color": None})

    color = frappe.db.get_value("qp_IQ_DemographicType", demographic_type, "dt_tag_color")

    values = frappe.get_all(
        "qp_IQ_ContactAdditionalDetail",
        filters={"cad_demographic_type": demographic_type},
        fields=["cad_value"],
        distinct=True,
        order_by="cad_value"
    )
    
    return frappe._dict({
        "values": [d.get("cad_value") for d in values if d.get("cad_value")],
        "color": color
    })

@frappe.whitelist()
def get_filtered_contacts_count(filters='[]'):
    filters = json.loads(filters)
    user_contact_name = frappe.db.get_value("Contact", {"user": frappe.session.user, "custom_is_liseniq_contact": 0}, "name")
    user_company = get_current_active_company()

    base_filters = [
        ["Contact", "status", "in", ["Enabled", "Passive"]],
        ["Contact", "custom_is_liseniq_contact", "=", 1],
        ["Contact", "custom_is_deleted", "=", 0],
        ["Contact", "custom_status", "!=", "Inactivo"]
    ]
    if user_company:
        base_filters.append(["Contact", "custom_company", "=", user_company])

    if user_contact_name:
        base_filters.append(["Contact", "name", "!=", user_contact_name])

    if not filters:
        all_contacts = frappe.get_list(
            "Contact", 
            filters=base_filters, 
            fields=["name", "first_name", "last_name"],
            ignore_permissions=True
        )
        contacts_for_modal = [{"name": c.name, "Nombre": f"{c.first_name} {c.last_name or ''}".strip()} for c in all_contacts]
        return {
            "count": len(all_contacts),
            "headers": ["Nombre"],
            "contacts": contacts_for_modal
        }

    where_conditions = []
    params = []
    demographic_ids = []
    
    for f in filters:
        demographic_type = f.get("demographic_type")
        values = f.get("values")
        if demographic_type and values:
            demographic_ids.append(demographic_type)
            value_placeholders = ','.join(['%s'] * len(values))
            where_conditions.append(f"(cad_demographic_type = %s AND cad_value IN ({value_placeholders}))")
            params.append(demographic_type)
            params.extend(values)

    if not where_conditions:
        return {"count": 0, "headers": ["Nombre"], "contacts": []}

    query = f"""
        SELECT parent
        FROM `tabqp_IQ_ContactAdditionalDetail`
        WHERE {' OR '.join(where_conditions)}
        GROUP BY parent
        HAVING COUNT(DISTINCT cad_demographic_type) = %s
    """
    params.append(len(filters))

    matching_contact_names = [row[0] for row in frappe.db.sql(query, tuple(params))]

    if not matching_contact_names:
        return {"count": 0, "headers": ["Nombre"], "contacts": []}

    contact_filters = {
        "name": ["in", matching_contact_names], 
        "status": ["in", ["Enabled", "Passive"]],
        "custom_is_liseniq_contact": 1,
        "custom_is_deleted": 0,
        "custom_status": ["!=", "Inactivo"]
    }
    if user_contact_name:
        contact_filters["name"] = ["in", [name for name in matching_contact_names if name != user_contact_name]]

    if user_company:
        contact_filters["custom_company"] = user_company


    contact_docs = frappe.get_all(
        "Contact",
        filters=contact_filters,
        fields=["name", "first_name", "last_name"],
        ignore_permissions=True
    )
    
    demographic_map_docs = frappe.get_all(
        "qp_IQ_DemographicType",
        filters={"name": ["in", list(set(demographic_ids))]},
        fields=["name", "dt_title"]
    )
    id_to_title_map = {doc.name: doc.dt_title for doc in demographic_map_docs}
    
    headers = ["Nombre"] + [id_to_title_map[demo_id] for demo_id in demographic_ids if demo_id in id_to_title_map]

    demographic_details = frappe.get_all(
        "qp_IQ_ContactAdditionalDetail",
        filters={"parent": ["in", [c.name for c in contact_docs]]},
        fields=["parent", "cad_demographic_type", "cad_value"]
    )

    details_map = {}
    for detail in demographic_details:
        if detail.parent not in details_map:
            details_map[detail.parent] = {}
        if detail.cad_demographic_type in id_to_title_map:
            demographic_title = id_to_title_map[detail.cad_demographic_type]
            details_map[detail.parent][demographic_title] = detail.cad_value

    contacts_for_modal = []
    for contact in contact_docs:
        contact_data = {"name": contact.name, "Nombre": f"{contact.first_name} {contact.last_name or ''}".strip()}
        contact_specific_details = details_map.get(contact.name, {})
        for header in headers:
            if header != "Nombre":
                contact_data[header] = contact_specific_details.get(header, "N/A")
        contacts_for_modal.append(contact_data)

    return {"count": len(contact_docs), "headers": headers, "contacts": contacts_for_modal}

@frappe.whitelist()
def delete_measurement_contacts(survey_name, contact_names):
    try:
        if isinstance(contact_names, str):
            try:
                contact_names = json.loads(contact_names)
            except Exception:
                contact_names = [contact_names]
        if not isinstance(contact_names, (list, tuple)) or not contact_names:
            return {"status": "error", "message": _("Lista de contactos inválida.")}

        survey = frappe.get_doc("qp_IQ_Survey", survey_name)
        user_company = get_current_active_company()
        if not user_company or survey.su_owner != user_company:
            return {"status": "error", "message": _("No tiene permisos para modificar esta medición.")}

        removed_no_response = []
        removed_with_response = []
        not_found = []
        errors = []

        for contact_name in contact_names:
            try:
                rec = frappe.db.get_value(
                    "qp_IQ_SurveyRecipient",
                    {"sr_survey": survey.name, "sr_contact": contact_name},
                    ["name", "sr_status"],
                    as_dict=True
                )

                if not rec:
                    not_found.append(contact_name)
                    continue

                responded = (rec.get("sr_status") == "Responded")
                if responded:
                    found_responses = frappe.get_all(
                        "Survey Response",
                        filters={"survey": survey.su_name, "user": contact_name},
                        fields=["name"]
                    )
                    for r in found_responses:
                        try:
                            frappe.delete_doc("Survey Response", r.name, ignore_permissions=True)
                        except Exception as e_del_resp:
                            errors.append(f"Contacto {contact_name}: no se pudo eliminar Survey Response {r.name}: {e_del_resp}")

                    frappe.delete_doc("qp_IQ_SurveyRecipient", rec.name, ignore_permissions=True)
                    removed_with_response.append(contact_name)
                else:
                    frappe.delete_doc("qp_IQ_SurveyRecipient", rec.name, ignore_permissions=True)
                    removed_no_response.append(contact_name)

            except Exception as e_item:
                errors.append(f"{contact_name}: {e_item}")

        frappe.db.commit()
        return {
            "status": "success",
            "removed_without_response": removed_no_response,
            "removed_with_response": removed_with_response,
            "not_found": not_found,
            "errors": errors
        }

    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "delete_measurement_contacts")
        return {"status": "error", "message": str(e)}

def _process_manual_questions(questions_data, user_company, user_contact):
    """
    Procesa y guarda preguntas manuales en la base de datos (Doctype qp_IQ_Question)
    Retorna un diccionario de mapeo entre el ID temporal ('manual-...') y el ID real.
    """
    manual_question_map = {}
    if not questions_data:
        return manual_question_map

    for q in questions_data:
        q_id = q.get("id", "")
        if q_id.startswith("manual-"):
            question_text = q["text"]
            
            existing_question = None
            if not q_id.startswith("manual-edited-"):
                existing_question = frappe.db.exists("qp_IQ_Question", {"qn_statement": question_text, "qn_owner": user_company})

            if existing_question:
                manual_question_map[q_id] = existing_question
            else:
                new_question = frappe.new_doc("qp_IQ_Question")
                new_question.qn_statement = question_text
                new_question.qn_type = q["type"]
                new_question.qn_creator = user_contact
                new_question.qn_owner = user_company
                
                if q.get("demographic"):
                    new_question.qn_demographic = _get_or_create_demographic_type(
                        q.get("demographic"), "Dimension", user_company
                    )

                if q.get("options"):
                    if q.get("typeName") == "Likert" or (isinstance(q.get("options")[0], dict) and "value" in q.get("options")[0]):
                        for opt in q["options"]:
                            new_question.append("qn_response_options", {
                                "qo_option_text": opt["text"] if isinstance(opt, dict) else opt,
                                "qo_option_value": opt["value"] if isinstance(opt, dict) and "value" in opt else opt,
                                "qo_url": (opt.get("url") if isinstance(opt, dict) and "url" in opt else None)
                            })
                    else:
                        for opt_text in q["options"]:
                            new_question.append("qn_response_options", {"qo_option_text": opt_text, "qo_option_value": opt_text})
                
                if q.get("negative_statement"): new_question.qn_statement_negative = q["negative_statement"]
                if q.get("positive_statement"): new_question.qn_statement_positive = q["positive_statement"]
                if q.get("nps_min") is not None: new_question.qn_nps_min = q["nps_min"]
                if q.get("nps_max") is not None: new_question.qn_nps_max = q["nps_max"]

                if q.get("qp_others"): new_question.qp_others = 1
                if q.get("qp_none_above"): new_question.qp_none_above = 1
                
                new_question.qn_optional = q.get("qn_optional", 0)

                q_mnemonic = frappe.db.get_value("qp_IQ_QuestionType", q["type"], "qnt_mnemonico") if q.get("type") else None
                if q.get("category_name") == "Liderazgo" and q_mnemonic in ("scale_likert", "scale_emoji") and q.get("qp_dont_know"):
                    new_question.qp_dont_know = 1
                    scope_val = q.get("qp_dont_know_scope")
                    new_question.qp_dont_know_scope = scope_val if scope_val in ("Pares", "Todos los colaboradores") else "Pares"
                else:
                    new_question.qp_dont_know = 0
                    new_question.qp_dont_know_scope = "Pares"

                topic_val = q.get("culture") or q.get("qp_topic_title") or q.get("qp_topic")
                if topic_val:
                    new_question.qp_topic = _get_or_create_demographic_type(
                        topic_val, "Tema", user_company
                    )
                    
                new_question.insert(ignore_permissions=True)
                manual_question_map[q_id] = new_question.name

    return manual_question_map

def _build_survey_elements(questions_data, manual_question_map):
    """
    Construye y retorna los elementos JSON para integrarlos a SurveyJS a partir 
    de la lista de preguntas procesada.
    """
    question_types_map = {qt.name: qt for qt in frappe.get_all("qp_IQ_QuestionType", fields=["name", "qnt_type_name", "qnt_mnemonico"])}
    elements = []

    LIKERT_ICON_MAP = {
        5: "/files/aiq - totalmente de acuerdo.png",
        4: "/files/aiq - de acuerdo.png",
        3: "/files/aiq - ni de acuerdo ni desacuerdo.png",
        2: "/files/aiq - desacuerdo.png",
        1: "/files/aiq - totalmente desacuerdo.png",
    }
    
    for q in questions_data:
        question_name = manual_question_map.get(q["id"]) if q.get("id", "").startswith("manual-") else q["id"]
        qt_info = question_types_map.get(q["type"], {})
        question_type_mnemonic = qt_info.get("qnt_mnemonico")
        
        surveyjs_type = "text"
        if question_type_mnemonic == "radio_group": surveyjs_type = "radiogroup"
        elif question_type_mnemonic == "text_area": surveyjs_type = "comment"
        elif question_type_mnemonic == "score_nps": surveyjs_type = "rating"
        elif question_type_mnemonic in ["scale_likert", "scale_emoji"]: surveyjs_type = "imagepicker"
        elif question_type_mnemonic == "check_group": surveyjs_type = "checkbox"
        elif question_type_mnemonic == "text_short": surveyjs_type = "text"

        element = {
            "type": surveyjs_type,
            "name": question_name,
            "title": q["text"],
            "isRequired": False if q.get("qn_optional") else True
        }

        if question_type_mnemonic == "scale_likert":
            choices = []
            try:
                if question_name:
                    q_doc = frappe.get_doc("qp_IQ_Question", question_name)
                    if q_doc and q_doc.qn_response_options:
                        for opt in q_doc.qn_response_options:
                            try: val_int = int(opt.qo_option_value)
                            except Exception: val_int = None
                            image_url = getattr(opt, "qo_url", None) or (LIKERT_ICON_MAP.get(val_int) if val_int else None)
                            choices.append({
                                "text": opt.qo_option_text,
                                "value": opt.qo_option_value,
                                "imageLink": image_url if image_url else "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
                            })
            except Exception:
                choices = []
            element["choices"] = choices
            element["showLabel"] = True
            element["multiSelect"] = False
            element["imageFit"] = "contain"
            element["imageHeight"] = 32
            element["imageWidth"] = 32
            element["choicesOrder"] = "none"

        elif question_type_mnemonic == "scale_emoji":
            choices = []
            try:
                if question_name:
                    q_doc = frappe.get_doc("qp_IQ_Question", question_name)
                    if q_doc and q_doc.qn_response_options:
                        for opt in q_doc.qn_response_options:
                            choices.append({
                                "text": opt.qo_option_text,
                                "value": opt.qo_option_value,
                                "imageLink": opt.qo_url if opt.qo_url else "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
                            })
            except Exception:
                choices = []
            element["choices"] = choices
            element["showLabel"] = True
            element["multiSelect"] = False
            element["imageFit"] = "contain"
            element["imageHeight"] = 32
            element["imageWidth"] = 32
            element["choicesOrder"] = "none"

        elif question_type_mnemonic == "radio_group" and q.get("options"):
            element["choices"] = q["options"]
            
        elif question_type_mnemonic == "check_group":
            if q.get("options"):
                element["choices"] = q["options"]
            if q.get("qp_others"):
                element["hasOther"] = True
                element["otherText"] = "Otros"
            if q.get("qp_none_above"):
                element["hasNone"] = True
                element["noneText"] = "Ninguna de las anteriores"

        elif question_type_mnemonic == "score_nps":
            element["rateMin"] = q.get("nps_min", 1)
            element["rateMax"] = q.get("nps_max", 10)
            element["minRateDescription"] = "NADA PROBABLE"
            element["maxRateDescription"] = "MUY PROBABLE"
            element["rateDescriptionLocation"] = "top"
            
        elif question_type_mnemonic == "text_short":
            element["maxLength"] = 70

        elements.append(element)
        
    return elements

def _build_preview_survey_elements(questions_data, is_leadership=False, test_role="Autoevaluación"):
    """
    Construye los elementos de SurveyJS en memoria para la Encuesta de Prueba (sin insertar registros en BD).
    Soporta tanto preguntas existentes en qp_IQ_Question como preguntas manuales aún no guardadas,
    y aplica enunciados hacia terceros (qn_statement_others) cuando es 360° en rol Evaluador.
    """
    if not questions_data:
        return []

    question_types_map = {
        qt.name: qt
        for qt in frappe.get_all("qp_IQ_QuestionType", fields=["name", "qnt_type_name", "qnt_mnemonico"])
    }
    elements = []

    LIKERT_ICON_MAP = {
        5: "/files/aiq - totalmente de acuerdo.png",
        4: "/files/aiq - de acuerdo.png",
        3: "/files/aiq - ni de acuerdo ni desacuerdo.png",
        2: "/files/aiq - desacuerdo.png",
        1: "/files/aiq - totalmente desacuerdo.png",
    }
    DEFAULT_LIKERT_OPTIONS = [
        {"text": "Totalmente de acuerdo", "value": 5},
        {"text": "De acuerdo", "value": 4},
        {"text": "Ni de acuerdo ni en desacuerdo", "value": 3},
        {"text": "En desacuerdo", "value": 2},
        {"text": "Totalmente en desacuerdo", "value": 1},
    ]
    transparent_gif = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
    use_others = bool(is_leadership and test_role and test_role != "Autoevaluación")

    for idx, q in enumerate(questions_data):
        q_id = str(q.get("id") or f"preview-q-{idx + 1}")
        is_manual = q_id.startswith("manual-")
        q_doc = None
        if not is_manual and frappe.db.exists("qp_IQ_Question", q_id):
            try:
                q_doc = frappe.get_doc("qp_IQ_Question", q_id)
            except Exception:
                q_doc = None

        qt_info = question_types_map.get(q.get("type"), {})
        question_type_mnemonic = qt_info.get("qnt_mnemonico")

        surveyjs_type = "text"
        if question_type_mnemonic == "radio_group":
            surveyjs_type = "radiogroup"
        elif question_type_mnemonic == "text_area":
            surveyjs_type = "comment"
        elif question_type_mnemonic == "score_nps":
            surveyjs_type = "rating"
        elif question_type_mnemonic in ["scale_likert", "scale_emoji"]:
            surveyjs_type = "imagepicker"
        elif question_type_mnemonic == "check_group":
            surveyjs_type = "checkbox"
        elif question_type_mnemonic == "text_short":
            surveyjs_type = "text"

        title_text = q.get("text") or ""
        if use_others:
            other_stmt = (
                q.get("qn_statement_others")
                or q.get("statement_others")
                or (getattr(q_doc, "qn_statement_others", None) if q_doc else None)
            )
            if other_stmt:
                title_text = other_stmt

        element = {
            "type": surveyjs_type,
            "name": q_id,
            "title": title_text,
            "isRequired": False if q.get("qn_optional") else True
        }

        if question_type_mnemonic == "scale_likert":
            choices = []
            if q_doc and q_doc.qn_response_options:
                for opt in q_doc.qn_response_options:
                    try:
                        val_int = int(opt.qo_option_value)
                    except Exception:
                        val_int = None
                    image_url = getattr(opt, "qo_url", None) or (LIKERT_ICON_MAP.get(val_int) if val_int else None)
                    choices.append({
                        "text": opt.qo_option_text,
                        "value": opt.qo_option_value,
                        "imageLink": image_url if image_url else transparent_gif
                    })
            else:
                raw_opts = q.get("options") or DEFAULT_LIKERT_OPTIONS
                for i_opt, opt in enumerate(raw_opts):
                    if isinstance(opt, dict):
                        opt_text = opt.get("text") or str(opt.get("value") or "")
                        opt_val = opt.get("value") if opt.get("value") is not None else (5 - i_opt)
                        opt_url = opt.get("url")
                    else:
                        opt_text = str(opt)
                        opt_val = 5 - i_opt
                        opt_url = None
                    try:
                        val_int = int(opt_val)
                    except Exception:
                        val_int = None
                    image_url = opt_url or (LIKERT_ICON_MAP.get(val_int) if val_int else None)
                    choices.append({
                        "text": opt_text,
                        "value": opt_val,
                        "imageLink": image_url if image_url else transparent_gif
                    })
            element["choices"] = choices
            element["showLabel"] = True
            element["multiSelect"] = False
            element["imageFit"] = "contain"
            element["imageHeight"] = 32
            element["imageWidth"] = 32
            element["choicesOrder"] = "none"

        elif question_type_mnemonic == "scale_emoji":
            choices = []
            if q_doc and q_doc.qn_response_options:
                for opt in q_doc.qn_response_options:
                    choices.append({
                        "text": opt.qo_option_text,
                        "value": opt.qo_option_value,
                        "imageLink": opt.qo_url if opt.qo_url else transparent_gif
                    })
            else:
                for opt in (q.get("options") or []):
                    if isinstance(opt, dict):
                        choices.append({
                            "text": opt.get("text") or "",
                            "value": opt.get("value") if opt.get("value") is not None else opt.get("text"),
                            "imageLink": opt.get("url") or transparent_gif
                        })
                    else:
                        choices.append({
                            "text": str(opt),
                            "value": str(opt),
                            "imageLink": transparent_gif
                        })
            element["choices"] = choices
            element["showLabel"] = True
            element["multiSelect"] = False
            element["imageFit"] = "contain"
            element["imageHeight"] = 32
            element["imageWidth"] = 32
            element["choicesOrder"] = "none"

        elif question_type_mnemonic == "radio_group" and q.get("options"):
            element["choices"] = q["options"]

        elif question_type_mnemonic == "check_group":
            if q.get("options"):
                element["choices"] = q["options"]
            if q.get("qp_others"):
                element["hasOther"] = True
                element["otherText"] = "Otros"
            if q.get("qp_none_above"):
                element["hasNone"] = True
                element["noneText"] = "Ninguna de las anteriores"

        elif question_type_mnemonic == "score_nps":
            element["rateMin"] = q.get("nps_min", 1)
            element["rateMax"] = q.get("nps_max", 10)
            element["minRateDescription"] = "NADA PROBABLE"
            element["maxRateDescription"] = "MUY PROBABLE"
            element["rateDescriptionLocation"] = "top"

        elif question_type_mnemonic == "text_short":
            element["maxLength"] = 70

        # Inyectar "No sabe / No responde" en previsualización Beta de Liderazgo (excluyendo Autoevaluación)
        if use_others and question_type_mnemonic in ("scale_likert", "scale_emoji"):
            dk_flag = q.get("qp_dont_know")
            dk_scope = q.get("qp_dont_know_scope")
            if dk_flag is None and q_doc:
                dk_flag = q_doc.get("qp_dont_know", 0)
            if not dk_scope and q_doc:
                dk_scope = q_doc.get("qp_dont_know_scope") or "Pares"
            dk_scope = (dk_scope or "Pares").strip()
            role_norm = (test_role or "").strip().lower()
            allow_dk = (dk_scope == "Todos los colaboradores") or (role_norm == "par")
            if dk_flag and allow_dk and isinstance(element.get("choices"), list):
                element["choices"].append({
                    "text": "No sabe / No responde",
                    "value": 0,
                    "imageLink": LIKERT_ICON_MAP[3]
                })

        elements.append(element)

    return elements

def _ensure_beta_preview_web_form():
    """
    Garantiza que exista un único Web Form genérico de previsualización (ruta: 'encuesta-de-prueba')
    sin asociarlo a ningún qp_IQ_Survey (custom_iq_survey = None), evitando guardar la medición en BD.
    """
    preview_route = "encuesta-de-prueba"
    preview_title = "Encuesta de Prueba"
    existing_wf_name = frappe.db.get_value("Web Form", {"route": preview_route}, "name")

    if existing_wf_name:
        wf_doc = frappe.get_doc("Web Form", existing_wf_name)
        needs_save = False
        if wf_doc.client_script != WEB_FORM_CLIENT_SCRIPT:
            wf_doc.client_script = WEB_FORM_CLIENT_SCRIPT
            needs_save = True
        if wf_doc.custom_css != WEB_FORM_CUSTOM_CSS:
            wf_doc.custom_css = WEB_FORM_CUSTOM_CSS
            needs_save = True
        if not wf_doc.published:
            wf_doc.published = 1
            needs_save = True
        if needs_save:
            wf_doc.save(ignore_permissions=True)
            frappe.db.commit()
        return preview_route

    web_form = frappe.new_doc("Web Form")
    web_form.title = preview_title
    web_form.route = preview_route
    web_form.doc_type = "Survey Response"
    web_form.module = "Frappe Survey"
    web_form.client_script = WEB_FORM_CLIENT_SCRIPT
    web_form.custom_css = WEB_FORM_CUSTOM_CSS
    web_form.published = 1
    web_form.custom_iq_survey = None

    survey_response_meta = frappe.get_meta("Survey Response")
    fieldtype_mapping = {"Long Text": "Text Editor"}
    for field in survey_response_meta.fields:
        if field.fieldtype not in ["Section Break", "Column Break", "Tab Break"]:
            web_form_fieldtype = fieldtype_mapping.get(field.fieldtype, field.fieldtype)
            is_hidden = field.hidden
            if field.fieldname in ["custom_evaluatee", "custom_evaluator", "responses", "response_json", "user", "survey"]:
                is_hidden = 1

            web_form.append("web_form_fields", {
                "fieldname": field.fieldname,
                "fieldtype": web_form_fieldtype,
                "label": field.label,
                "reqd": field.reqd,
                "options": field.options,
                "hidden": is_hidden,
                "read_only": field.read_only,
                "default": field.default,
                "description": field.description,
            })

    web_form.insert(ignore_permissions=True)
    frappe.db.commit()
    return preview_route

@frappe.whitelist()
def save_measurement(data):
    try:
        data = json.loads(data)
        email_data = data.get("email_customization") or {}
        email_use_default = bool(data.get("email_use_default"))
        welcome_use_default = bool(data.get("welcome_use_default"))
        
        final_survey_name = None

        if data.get("is_edit_mode") and data.get("doc_name"):
            survey = frappe.get_doc("qp_IQ_Survey", data["doc_name"])

            current_status = ""
            if survey.su_status:
                current_status = frappe.db.get_value("qp_IQ_SurveyStatus", survey.su_status, "se_status") or ""
                
            is_programada = (current_status == "Programada")
            name_changed = False

            if is_programada:
                new_name = data.get("name")
                if new_name and new_name != survey.su_name:
                    exists = frappe.get_all(
                        "qp_IQ_Survey",
                        filters=[
                            ["qp_IQ_Survey", "su_owner", "=", survey.su_owner],
                            ["qp_IQ_Survey", "su_name", "=", new_name],
                            ["qp_IQ_Survey", "name", "!=", survey.name],
                        ],
                        fields=["name"],
                        limit_page_length=1
                    )
                    if exists:
                        return {"status": "error", "message": _("Ya existe una medición con ese nombre para su empresa.")}

                    survey.su_name = new_name
                    name_changed = True

                    # Al cambiar el nombre, forzamos la regeneración del token y el link público
                    survey.su_public_link = None
                    survey.su_public_token = None
                    survey.su_custom_generate_public_link = 1

            survey.su_end_date = data.get("endDate")
            if data.get("startDate"):
                survey.su_start_date = data.get("startDate")

            reminders = data.get("reminders")
            if reminders:
                survey.su_send_reminders = 1
                survey.su_reminder_frequency = reminders.get("frequency")
                survey.su_reminder_max = reminders.get("max")
            else:
                survey.su_send_reminders = 0
                survey.su_reminder_frequency = None
                survey.su_reminder_max = None

            survey.su_is_leadership = 1 if data.get("is_leadership") else 0
            survey.su_invitation_subject = email_data.get("invitation_subject")
            survey.su_invitation_body = email_data.get("invitation_body")
            survey.su_reminder_subject = email_data.get("reminder_subject")
            survey.su_reminder_body = email_data.get("reminder_body")
            survey.su_term_subject = email_data.get("welcome_subject")
            survey.su_term_body = email_data.get("welcome_body")
            
            survey.su_default_notif = "1" if email_use_default else "0"
            survey.su_default_welcome = "1" if welcome_use_default else "0"

            manual_map = {}
            if is_programada and data.get("questions") is not None:
                user_contact = frappe.db.get_value("Contact", {"user": frappe.session.user, "custom_is_liseniq_contact": 0}, "name")
                user_company = survey.su_owner
                
                manual_map = _process_manual_questions(data["questions"], user_company, user_contact)
                
                survey.set("su_questions", [])
                for q in data["questions"]:
                    q_id = q.get("id", "")
                    question_name = manual_map.get(q_id) if str(q_id).startswith("manual-") else q_id
                    if question_name:
                        survey.append("su_questions", {"sq_question": question_name})

            if is_programada:
                surveyjs_doc_name = frappe.db.get_value("Survey", {"custom_iq_survey": survey.name}, "name")
                web_form_name = frappe.db.get_value("Web Form", {"custom_iq_survey": survey.name}, "name")
                
                if name_changed:
                    if surveyjs_doc_name:
                        try:
                            frappe.delete_doc("Survey", surveyjs_doc_name, ignore_permissions=True, force=True)
                        except Exception as e:
                            frappe.log_error(f"Error al eliminar Survey: {e}", "save_measurement")
                            
                    if web_form_name:
                        try:
                            frappe.delete_doc("Web Form", web_form_name, ignore_permissions=True, force=True)
                        except Exception as e:
                            frappe.log_error(f"Error al eliminar Web Form: {e}", "save_measurement")

                    elements = _build_survey_elements(data["questions"], manual_map) if data.get("questions") is not None else []
                    
                    surveyjs_doc = frappe.new_doc("Survey")
                    surveyjs_doc.name = survey.su_name
                    surveyjs_doc.title = survey.su_name
                    surveyjs_doc.custom_iq_survey = survey.name
                    surveyjs_doc.survey_json = json.dumps({
                        "title": survey.su_name,
                        "description": "",
                        "pages": [{"name": "page1", "elements": elements}]
                    })
                    surveyjs_doc.insert(ignore_permissions=True)
                    
                    web_form_route = survey.su_name.lower().replace(" ", "-")           
                    web_form = frappe.new_doc("Web Form")
                    web_form.title = survey.su_name
                    web_form.route = web_form_route
                    web_form.doc_type = "Survey Response"
                    web_form.module = "Frappe Survey"
                    web_form.client_script = WEB_FORM_CLIENT_SCRIPT
                    web_form.custom_css = WEB_FORM_CUSTOM_CSS
                    web_form.published = 1
                    web_form.custom_iq_survey = survey.name

                    survey_response_meta = frappe.get_meta("Survey Response")
                    fieldtype_mapping = {"Long Text": "Text Editor"}
                    for field in survey_response_meta.fields:
                        if field.fieldtype not in ["Section Break", "Column Break", "Tab Break"]:
                            web_form_fieldtype = fieldtype_mapping.get(field.fieldtype, field.fieldtype)
                            
                            is_hidden = field.hidden
                            if field.fieldname in ["custom_evaluatee", "custom_evaluator", "responses", "response_json", "user", "survey"]:
                                is_hidden = 1

                            web_form.append("web_form_fields", {
                                "fieldname": field.fieldname,
                                "fieldtype": web_form_fieldtype,
                                "label": field.label,
                                "reqd": field.reqd,
                                "options": field.options,
                                "hidden": is_hidden,
                                "read_only": field.read_only,
                                "default": field.default,
                                "description": field.description,
                            })
                    web_form.insert(ignore_permissions=True)

                else:
                    if surveyjs_doc_name:
                        surveyjs_doc = frappe.get_doc("Survey", surveyjs_doc_name)
                        surveyjs_doc.title = survey.su_name
                        
                        if data.get("questions") is not None:
                            elements = _build_survey_elements(data["questions"], manual_map)
                            surveyjs_doc.survey_json = json.dumps({
                                "title": survey.su_name,
                                "description": "",
                                "pages": [{"name": "page1", "elements": elements}]
                            })
                        else:
                            try:
                                s_json = json.loads(surveyjs_doc.survey_json)
                                s_json["title"] = survey.su_name
                                surveyjs_doc.survey_json = json.dumps(s_json)
                            except Exception:
                                pass
                                
                        surveyjs_doc.save(ignore_permissions=True)
                    
                    if web_form_name:
                        web_form_doc = frappe.get_doc("Web Form", web_form_name)
                        web_form_doc.title = survey.su_name
                        web_form_doc.route = survey.su_name.lower().replace(" ", "-")
                        web_form_doc.client_script = WEB_FORM_CLIENT_SCRIPT
                        web_form_doc.custom_css = WEB_FORM_CUSTOM_CSS
                        web_form_doc.save(ignore_permissions=True)

            survey.save(ignore_permissions=True)
            frappe.db.commit()
            final_survey_name = survey.name

            # Lógica de actualización de Contactos
            rs_not_sent = frappe.get_value("qp_IQ_RecipientStatus", {"rs_status": "Not Sent"}, "name") or "Not Sent"
            
            if survey.su_is_leadership:
                leadership_network = data.get("leadershipNetwork", [])
                if leadership_network:
                    existing_recipients = frappe.get_all("qp_IQ_SurveyRecipient", filters={"sr_survey": survey.name}, fields=["name", "sr_contact", "sr_evaluating_to", "sr_evaluation_role"])
                    existing_pairs = {(r.sr_evaluating_to, r.sr_contact, r.sr_evaluation_role) for r in existing_recipients}
                    
                    for network in leadership_network:
                        leader_id = network.get("leader", {}).get("id")
                        for ev in network.get("evaluators", []):
                            evaluator_id = ev.get("id")
                            role_label = ev.get("role")
                            
                            if (evaluator_id, leader_id, role_label) not in existing_pairs:
                                has_responded = frappe.db.exists("Survey Response", {"survey": survey.su_name, "user": evaluator_id, "custom_evaluatee": leader_id})
                                if not has_responded:
                                    doc_vals = {
                                        "doctype": "qp_IQ_SurveyRecipient",
                                        "sr_survey": survey.name,
                                        "sr_contact": leader_id,
                                        "sr_evaluating_to": evaluator_id,
                                        "sr_status": rs_not_sent
                                    }
                                    if not ev.get("isAuto") and role_label:
                                        doc_vals["sr_evaluation_role"] = role_label
                                    elif ev.get("isAuto"):
                                        doc_vals["sr_evaluation_role"] = "Autoevaluación"
                                    
                                    frappe.get_doc(doc_vals).insert(ignore_permissions=True)

            elif data.get("contacts", {}).get("surveyType") != "anonymous_link":
                contacts_data = data.get("contacts", {})
                new_contacts = contacts_data.get("list", [])
                if new_contacts:
                    existing_recipients = frappe.get_all(
                        "qp_IQ_SurveyRecipient",
                        filters={"sr_survey": survey.name},
                        fields=["sr_contact"]
                    )
                    existing_contact_names = set(r["sr_contact"] for r in existing_recipients if r["sr_contact"])

                    for contact in new_contacts:
                        contact_name = contact.get("name")
                        if not contact_name or contact_name in existing_contact_names:
                            continue

                        has_responded = frappe.db.exists(
                            "Survey Response",
                            {"survey": survey.su_name, "user": contact_name}
                        )
                        if has_responded:
                            continue

                        frappe.get_doc({
                            "doctype": "qp_IQ_SurveyRecipient",
                            "sr_survey": survey.name,
                            "sr_contact": contact_name,
                            "sr_status": rs_not_sent
                        }).insert(ignore_permissions=True)
                        
            frappe.db.commit()

            try:
                frappe.call("liseniq.tasks.send_pending_links_for_survey", survey_name=survey.name)
            except Exception:
                frappe.log_error(frappe.get_traceback(), "save_measurement.send_pending_links_on_edit")

        else:
            # === MODO CREACION ===
            user_contact = frappe.db.get_value("Contact", {"user": frappe.session.user, "custom_is_liseniq_contact": 0}, "name")
            user_company = get_current_active_company()

            manual_question_map = _process_manual_questions(data.get("questions"), user_company, user_contact)
            
            surveyjs_doc_name = None
            web_form_doc_name = None
            
            if data.get("questions"):
                elements = _build_survey_elements(data["questions"], manual_question_map)

                survey_json_content = {
                    "title": data["name"],
                    "description": "",
                    "pages": [{"name": "page1", "elements": elements}]
                }

                surveyjs_doc = frappe.new_doc("Survey")
                surveyjs_doc.name = data["name"]
                surveyjs_doc.title = data["name"]
                surveyjs_doc.custom_iq_survey = None
                surveyjs_doc.survey_json = json.dumps(survey_json_content)
                surveyjs_doc.insert(ignore_permissions=True)
                surveyjs_doc_name = surveyjs_doc.name

                web_form_route = data["name"].lower().replace(" ", "-")           
                web_form = frappe.new_doc("Web Form")
                web_form.title = data["name"]
                web_form.route = web_form_route
                web_form.doc_type = "Survey Response"
                web_form.module = "Frappe Survey"
                web_form.client_script = WEB_FORM_CLIENT_SCRIPT
                web_form.custom_css = WEB_FORM_CUSTOM_CSS
                web_form.published = 1
                web_form.custom_iq_survey = None

                survey_response_meta = frappe.get_meta("Survey Response")
                fieldtype_mapping = {"Long Text": "Text Editor"}
                for field in survey_response_meta.fields:
                    if field.fieldtype not in ["Section Break", "Column Break", "Tab Break"]:
                        web_form_fieldtype = fieldtype_mapping.get(field.fieldtype, field.fieldtype)
                        
                        is_hidden = field.hidden
                        if field.fieldname in ["custom_evaluatee", "custom_evaluator", "responses", "response_json", "user", "survey"]:
                            is_hidden = 1

                        web_form.append("web_form_fields", {
                            "fieldname": field.fieldname,
                            "fieldtype": web_form_fieldtype,
                            "label": field.label,
                            "reqd": field.reqd,
                            "options": field.options,
                            "hidden": is_hidden,
                            "read_only": field.read_only,
                            "default": field.default,
                            "description": field.description,
                        })
                web_form.insert(ignore_permissions=True)
                web_form_doc_name = web_form.name

            if not user_company:
                message = "El usuario actual no tiene una compañía activa asignada para definir la propiedad de la medición."
                frappe.log_error(message, "Error en save_measurement")
                return {"status": "error", "message": message}
            
            default_status_text = "Programada"
            status_name = frappe.db.get_value("qp_IQ_SurveyStatus", {"se_status": default_status_text}, "name")
            
            if not status_name:
                status_doc = frappe.new_doc("qp_IQ_SurveyStatus")
                status_doc.se_status = default_status_text
                status_doc.insert(ignore_permissions=True)
                status_name = status_doc.name
            
            survey = frappe.new_doc("qp_IQ_Survey")
            survey.su_name = data["name"]
            survey.su_owner = user_company
            survey.su_is_leadership = 1 if data.get("is_leadership") else 0
            survey.su_start_date = data.get("startDate")
            survey.su_end_date = data.get("endDate")
            survey.su_timezone = data.get("timezone")
            
            template_cache_key = f"measurement_template:{frappe.session.user}"
            template_name = (
                data.get("template_name")
                or frappe.request.args.get("template")
                or getattr(frappe.local, "template_name", None)
                or frappe.cache().get_value(template_cache_key)
            )
            if template_name:
                survey.su_template = template_name
                frappe.cache().delete_value(template_cache_key)
            
            contacts_data = data.get("contacts", {})
            survey_type = contacts_data.get("surveyType")
            response_type = contacts_data.get("responseType")

            if survey_type == 'anonymous_link':
                survey.su_is_anonymous = 1
                survey.su_custom_generate_public_link = 1
            else:
                survey.su_is_anonymous = 0 
                if survey_type == 'all':
                    survey.su_custom_generate_public_link = 0
                elif survey_type == 'selected':
                    survey.su_custom_generate_public_link = 1

            survey.su_status = status_name
            if data.get("reminders"):
                survey.su_send_reminders = 1
                survey.su_reminder_frequency = data["reminders"]["frequency"]
                survey.su_reminder_max = data["reminders"]["max"]
            else:
                survey.su_send_reminders = 0

            survey.su_invitation_subject = email_data.get("invitation_subject")
            survey.su_invitation_body = email_data.get("invitation_body")
            survey.su_reminder_subject = email_data.get("reminder_subject")
            survey.su_reminder_body = email_data.get("reminder_body")
            survey.su_term_subject = email_data.get("welcome_subject")
            survey.su_term_body = email_data.get("welcome_body")
            
            survey.su_default_notif = "1" if email_use_default else "0"
            survey.su_default_welcome = "1" if welcome_use_default else "0"

            if data.get("questions"):
                for q in data["questions"]:
                    question_name = manual_question_map.get(q["id"]) if q.get("id", "").startswith("manual-") else q["id"]
                    if question_name:
                        survey.append("su_questions", {"sq_question": question_name})

            survey.insert(ignore_permissions=True)
            frappe.db.commit()

            final_survey_name = survey.name
            
            # Relacionar el doc measurement con Survey y Web Form
            if surveyjs_doc_name:
                frappe.db.set_value("Survey", surveyjs_doc_name, "custom_iq_survey", final_survey_name)
            if web_form_doc_name:
                frappe.db.set_value("Web Form", web_form_doc_name, "custom_iq_survey", final_survey_name)
            
            rs_not_sent = frappe.get_value("qp_IQ_RecipientStatus", {"rs_status": "Not Sent"}, "name") or "Not Sent"

            if survey.su_is_leadership:
                leadership_network = data.get("leadershipNetwork", [])
                for network in leadership_network:
                    leader_id = network.get("leader", {}).get("id")
                    for ev in network.get("evaluators", []):
                        evaluator_id = ev.get("id")
                        role_label = ev.get("role")
                        
                        doc_vals = {
                            "doctype": "qp_IQ_SurveyRecipient",
                            "sr_survey": survey.name,
                            "sr_contact": leader_id,
                            "sr_evaluating_to": evaluator_id,
                            "sr_status": rs_not_sent
                        }
                        if not ev.get("isAuto") and role_label:
                            doc_vals["sr_evaluation_role"] = role_label
                        elif ev.get("isAuto"):
                            doc_vals["sr_evaluation_role"] = "Autoevaluación"
                            
                        frappe.get_doc(doc_vals).insert(ignore_permissions=True)
                frappe.db.commit()

            else:
                if survey_type == 'selected' and contacts_data.get("list"):
                    contact_names = [c.get("name") for c in contacts_data.get("list") if c.get("name")]
                    if contact_names:
                        for contact_name in contact_names:
                            frappe.get_doc({
                                "doctype": "qp_IQ_SurveyRecipient",
                                "sr_survey": survey.name,
                                "sr_contact": contact_name,
                                "sr_status": rs_not_sent
                            }).insert(ignore_permissions=True)
                    frappe.db.commit()

        frappe.db.commit()
        return {"status": "success", "message": f"Medición '{survey.su_name}' procesada exitosamente.", "docname": survey.name}
    
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "Error en save_measurement")
        return {"status": "error", "message": str(e)}

@frappe.whitelist()
def generate_leadership_excel_template():
    """ Genera la plantilla Excel para carga masiva de red 360° """
    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Carga_Masiva_360"
        
        # Headers principales
        ws.append(["email", "relacion"])
        
        # Datos de ejemplo
        ws.append(["ejemplo_lider@empresa.com", "Autoevaluación"])
        ws.append(["ejemplo_evaluador@empresa.com", "Evaluador"])
        
        # Recuperar Roles activos de Catalog Options
        catalog = frappe.db.get_value("qp_IQ_Catalog", {"ca_mnemonico": "measurement_roles"}, "name")
        roles = []
        if catalog:
            roles_data = frappe.get_all("qp_IQ_CatalogOptions", filters={"co_catalog": catalog, "co_is_active": 1}, fields=["co_label"])
            roles = [r.co_label for r in roles_data]
            
        # Segunda hoja con instrucciones y roles válidos
        ws_info = wb.create_sheet(title="Roles_Validos")
        ws_info.append(["Información Importante:"])
        ws_info.append(["- Inicie el bloque con el líder usando 'Autoevaluación' en la columna relacion."])
        ws_info.append(["- Las siguientes filas serán los evaluadores asignados a ese líder."])
        ws_info.append([])
        ws_info.append(["ROLES PERMITIDOS (copiar exactamente):"])
        ws_info.append(["Autoevaluación"])
        
        row_idx = 7
        for r in roles:
            ws_info.append([r])
            row_idx += 1

        # Añadir lista desplegable en la columna relacion (B) de la hoja principal
        formula = f"='Roles_Validos'!$A$6:$A${row_idx - 1}"
        dv = DataValidation(type="list", formula1=formula, allow_blank=True)
        dv.error = 'Debe seleccionar un rol válido de la lista desplegable.'
        dv.errorTitle = 'Rol Inválido'
        dv.prompt = 'Seleccione un rol de la lista.'
        dv.promptTitle = 'Relación'
        
        ws.add_data_validation(dv)
        dv.add('B2:B1000')

        stream = BytesIO()
        wb.save(stream)
        stream.seek(0)
        
        return base64.b64encode(stream.read()).decode('utf-8')
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "generate_leadership_excel_template")
        return None

@frappe.whitelist()
def process_leadership_excel(file_base64):
    """ Procesa el Excel subido en base64 para construir la red 360 """
    try:
        # Decodificar el archivo Excel
        file_data = base64.b64decode(file_base64.split(",")[1])
        wb = openpyxl.load_workbook(BytesIO(file_data))
        ws = wb.active

        rows = list(ws.iter_rows(values_only=True))
        if not rows or len(rows) < 2:
            return {"status": "error", "message": "El archivo está vacío o no contiene datos válidos."}

        headers = [str(h).lower().strip() for h in rows[0] if h]
        if "email" not in headers or "relacion" not in headers:
            return {"status": "error", "message": "El archivo Excel debe contener exactamente las columnas 'email' y 'relacion'."}
        
        email_idx = headers.index("email")
        relacion_idx = headers.index("relacion")

        # Obtener todos los contactos de la empresa activa del usuario actual
        user_company = get_current_active_company()
        contacts = frappe.db.sql("""
            SELECT c.name, CONCAT(IFNULL(c.first_name, ''), ' ', IFNULL(c.last_name, '')) as full_name, ce.email_id
            FROM `tabContact` c
            LEFT JOIN `tabContact Email` ce ON ce.parent = c.name AND ce.parenttype = 'Contact'
            WHERE c.status IN ('Enabled', 'Passive')
            AND c.custom_is_liseniq_contact = 1
            AND c.custom_is_deleted = 0
            AND c.custom_company = %s
        """, (user_company,), as_dict=True)

        # Mapeo de emails (minúsculas) a la data de contacto
        email_map = {c.email_id.lower().strip(): {"id": c.name, "name_display": c.full_name.strip()} for c in contacts if c.email_id}

        # Roles válidos y activos
        catalog = frappe.db.get_value("qp_IQ_Catalog", {"ca_mnemonico": "measurement_roles"}, "name")
        valid_roles = []
        if catalog:
            roles_data = frappe.get_all("qp_IQ_CatalogOptions", filters={"co_catalog": catalog, "co_is_active": 1}, fields=["co_label"])
            valid_roles = [r.co_label for r in roles_data]
            
        valid_roles_lower = {r.lower(): r for r in valid_roles}

        networks = []
        current_leader = None
        evaluators = []
        errors = []

        # Recorrer las filas del Excel
        for i, row in enumerate(rows[1:], start=2):
            if len(row) <= max(email_idx, relacion_idx):
                continue
                
            email = str(row[email_idx]).strip().lower() if row[email_idx] else None
            relacion = str(row[relacion_idx]).strip() if row[relacion_idx] else None

            if not email and not relacion:
                continue
                
            if not email:
                errors.append(f"Fila {i}: Falta el correo electrónico.")
                continue
                
            if not relacion:
                errors.append(f"Fila {i}: Falta la relación para {email}.")
                continue

            contact_info = email_map.get(email)
            if not contact_info:
                errors.append(f"Fila {i}: El correo '{email}' no corresponde a un contacto activo en su empresa.")
                continue

            relacion_lower = relacion.lower()

            if relacion_lower in ["autoevaluación", "autoevaluacion"]:
                # Guardar el bloque del líder anterior si existe
                if current_leader:
                    networks.append({"leader": current_leader, "evaluators": evaluators})
                
                # Iniciar un nuevo bloque de liderazgo
                current_leader = contact_info
                evaluators = [{
                    "id": contact_info["id"],
                    "name": contact_info["name_display"],
                    "role": "Autoevaluación",
                    "role_id": "Autoevaluación",
                    "isAuto": True
                }]
            else:
                if not current_leader:
                    errors.append(f"Fila {i}: Evaluador '{email}' encontrado antes de definir un líder (Se requiere una fila de 'Autoevaluación' primero).")
                    continue
                    
                if relacion_lower in valid_roles_lower:
                    real_role = valid_roles_lower[relacion_lower]
                    
                    # Evitar duplicados del mismo evaluador para un mismo líder
                    if not any(e["id"] == contact_info["id"] for e in evaluators):
                        evaluators.append({
                            "id": contact_info["id"],
                            "name": contact_info["name_display"],
                            "role": real_role,
                            "role_id": real_role,
                            "isAuto": False
                        })
                    else:
                        errors.append(f"El contacto {contact_info['name_display']} está repetido en la evaluación de {current_leader['name_display']} se tomó la primera relación y se omitieron el resto.")
                else:
                    errors.append(f"Fila {i}: La relación '{relacion}' no es válida o está inactiva.")

        # Guardar el último bloque leído
        if current_leader:
            networks.append({"leader": current_leader, "evaluators": evaluators})

        return {
            "status": "success", 
            "networks": networks,
            "errors": errors
        }
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "process_leadership_excel")
        return {"status": "error", "message": str(e)}

@frappe.whitelist()
def send_beta_measurement(measurement_data=None, beta_emails=None, test_role="Autoevaluación", survey_name=None):
    """
    Envía una Encuesta de prueba (Modo Piloto / Dry-Run) 100% efímera y sin estado en BD:
    - NO guarda ni modifica registros en qp_IQ_Survey, Survey, Contact ni qp_IQ_SurveyRecipient.
    - Construye la vista previa de la encuesta en memoria a partir de `measurement_data` y la guarda temporalmente en Redis (frappe.cache).
    - Genera un enlace hacia el Web Form genérico de prueba ('encuesta-de-prueba') con un JWT firmado ('beta': True, 'preview_id': ...).
    - Retorna siempre 'url', 'email_subject' y 'email_html' sin importar si el servidor de correo completó o no el envío.
    """
    try:
        user_company = get_current_active_company()
        if not user_company:
            return {"status": "error", "mail_sent": 0, "message": _("El envío del correo de la encuesta de prueba no fue exitoso.")}

        data = {}
        if measurement_data:
            data = json.loads(measurement_data) if isinstance(measurement_data, str) else dict(measurement_data)
        elif survey_name and frappe.db.exists("qp_IQ_Survey", survey_name):
            survey_doc = frappe.get_doc("qp_IQ_Survey", survey_name)
            if survey_doc.su_owner != user_company:
                return {"status": "error", "mail_sent": 0, "message": _("El envío del correo de la encuesta de prueba no fue exitoso.")}
            data = {
                "name": survey_doc.su_name,
                "is_leadership": bool(survey_doc.su_is_leadership),
                "endDate": survey_doc.su_end_date,
                "email_use_default": str(getattr(survey_doc, "su_default_notif", "1")) != "0",
                "welcome_use_default": str(getattr(survey_doc, "su_default_welcome", "1")) != "0",
                "email_customization": {
                    "invitation_subject": survey_doc.su_invitation_subject,
                    "invitation_body": survey_doc.su_invitation_body,
                    "welcome_subject": survey_doc.su_term_subject,
                    "welcome_body": survey_doc.su_term_body,
                },
                "questions": [
                    {
                        "id": sq.sq_question,
                        "text": frappe.db.get_value("qp_IQ_Question", sq.sq_question, "qn_statement") or "",
                        "type": frappe.db.get_value("qp_IQ_Question", sq.sq_question, "qn_type"),
                        "qn_optional": frappe.db.get_value("qp_IQ_Question", sq.sq_question, "qn_optional") or 0,
                        "nps_min": frappe.db.get_value("qp_IQ_Question", sq.sq_question, "qn_nps_min"),
                        "nps_max": frappe.db.get_value("qp_IQ_Question", sq.sq_question, "qn_nps_max"),
                        "qp_others": frappe.db.get_value("qp_IQ_Question", sq.sq_question, "qp_others") or 0,
                        "qp_none_above": frappe.db.get_value("qp_IQ_Question", sq.sq_question, "qp_none_above") or 0,
                    }
                    for sq in (survey_doc.su_questions or [])
                ]
            }

        su_name = (data.get("name") or "Encuesta de Prueba").strip()
        is_leadership = bool(data.get("is_leadership"))
        end_date = data.get("endDate")
        email_use_default = bool(data.get("email_use_default", True))
        welcome_use_default = bool(data.get("welcome_use_default", True))
        email_data = data.get("email_customization") or {}
        questions_list = data.get("questions")

        # Si estaba en modo edición de una medición ya en curso y questions no vino en el payload, leer las preguntas actuales sin modificar BD
        if questions_list is None and data.get("doc_name") and frappe.db.exists("qp_IQ_Survey", data.get("doc_name")):
            existing_survey = frappe.get_doc("qp_IQ_Survey", data.get("doc_name"))
            questions_list = []
            for sq in (existing_survey.su_questions or []):
                q_doc = frappe.get_doc("qp_IQ_Question", sq.sq_question)
                questions_list.append({
                    "id": q_doc.name,
                    "text": q_doc.qn_statement,
                    "type": q_doc.qn_type,
                    "options": [opt.qo_option_text for opt in (q_doc.qn_response_options or [])],
                    "nps_min": q_doc.qn_nps_min,
                    "nps_max": q_doc.qn_nps_max,
                    "qp_others": q_doc.get("qp_others", 0),
                    "qp_none_above": q_doc.get("qp_none_above", 0),
                    "qn_optional": q_doc.get("qn_optional", 0),
                    "qp_dont_know": q_doc.get("qp_dont_know", 0),
                    "qp_dont_know_scope": q_doc.get("qp_dont_know_scope") or "Pares"
                })
        questions_list = questions_list or []

        if isinstance(beta_emails, str):
            try:
                parsed_emails = json.loads(beta_emails)
            except Exception:
                parsed_emails = [e.strip() for e in beta_emails.split(",") if e.strip()]
        elif isinstance(beta_emails, (list, tuple)):
            parsed_emails = list(beta_emails)
        else:
            parsed_emails = []

        email_regex = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
        clean_emails = []
        for raw_email in parsed_emails:
            em = str(raw_email or "").strip().lower()
            if em and email_regex.match(em) and em not in clean_emails:
                clean_emails.append(em)

        if not clean_emails:
            return {"status": "error", "mail_sent": 0, "message": _("El envío del correo de la encuesta de prueba no fue exitoso.")}

        secret = _get_jwt_secret()
        if not secret:
            return {"status": "error", "mail_sent": 0, "message": _("El envío del correo de la encuesta de prueba no fue exitoso.")}

        # Construir elementos de SurveyJS en memoria sin crear registros en qp_IQ_Question ni Survey
        elements = _build_preview_survey_elements(questions_list, is_leadership=is_leadership, test_role=test_role)
        survey_json_str = json.dumps({
            "title": su_name,
            "description": "",
            "pages": [{"name": "page1", "elements": elements}]
        })

        # Construir asunto y mensaje de bienvenida en memoria
        if welcome_use_default:
            welcome_subject = f"¡Bienvenido/a a la medición {su_name}!"
            raw_markdown = generate_default_welcome_markdown({
                "nombre_medicion": su_name,
                "numero_preguntas": len(questions_list)
            })
            welcome_message = md_to_html(raw_markdown)
        else:
            welcome_subject = email_data.get("welcome_subject") or su_name
            welcome_message = email_data.get("welcome_body") or ""

        if welcome_message:
            welcome_message += get_legal_modals_html()

        # Guardar previsualización efímera en Redis (frappe.cache) por 48 horas sin tocar las tablas de mediciones
        preview_id = frappe.generate_hash(length=12)
        preview_cache_payload = {
            "name": su_name,
            "is_leadership": 1 if is_leadership else 0,
            "role": test_role or "Autoevaluación",
            "survey_json": survey_json_str,
            "welcome_subject": welcome_subject,
            "welcome_message": welcome_message
        }
        frappe.cache().set_value(
            f"liseniq_beta_preview:{preview_id}",
            json.dumps(preview_cache_payload),
            expires_in_sec=172800
        )

        # Garantizar el Web Form contenedor genérico ('encuesta-de-prueba')
        web_form_route = _ensure_beta_preview_web_form()

        payload = {
            "sur": su_name,
            "beta": True,
            "preview_id": preview_id,
            "role": test_role or "Autoevaluación",
            "iat": int(time())
        }
        token = jwt.encode(payload, secret, algorithm="HS256")
        if isinstance(token, bytes):
            token = token.decode("utf-8")

        base_url = frappe.utils.get_url(web_form_route)
        unique_url = f"{base_url}?new=1&token={token}"

        is_custom_email = not email_use_default
        custom_inv_subject = email_data.get("invitation_subject")
        custom_inv_body = email_data.get("invitation_body")

        base_subject = (
            custom_inv_subject
            if (is_custom_email and custom_inv_subject)
            else f"Bienvenido(a) al proceso de Medición - {su_name}"
        )
        subject = f"[ENCUESTA DE PRUEBA] {base_subject}"

        end_date_html = ""
        if end_date:
            end_date_html = f'<p>La fecha máxima para diligenciar esta encuesta es el <strong>{end_date}</strong></p>'

        html_body = _get_invitation_html(
            su_name,
            custom_inv_body,
            end_date_html,
            unique_url,
            is_custom_email
        )

        sender_formatted = None
        try:
            sender_email = None
            notification_email_account = frappe.db.get_value("qp_IQ_Company", user_company, "co_notification_email")
            if notification_email_account:
                sender_email = frappe.db.get_value("Email Account", notification_email_account, "email_id")
            if not sender_email:
                sender_email = frappe.db.get_value("Email Account", {"default_outgoing": 1}, "email_id")

            if sender_email:
                sender_formatted = formataddr((_get_notification_sender_name(), sender_email))
        except Exception:
            sender_formatted = None

        mail_sent_count = 0

        for email in clean_emails:
            sendmail_kwargs = {
                "recipients": [email],
                "subject": subject,
                "message": html_body,
                "now": True
            }
            if sender_formatted:
                sendmail_kwargs["sender"] = sender_formatted

            try:
                frappe.sendmail(**sendmail_kwargs)
                mail_sent_count += 1
            except Exception as e_mail_now:
                try:
                    fallback_kwargs = {
                        "recipients": [email],
                        "subject": subject,
                        "message": html_body,
                        "now": False
                    }
                    frappe.sendmail(**fallback_kwargs)
                    mail_sent_count += 1
                except Exception:
                    frappe.log_error(
                        f"Error enviando correo de prueba a {email}: {e_mail_now}\n{frappe.get_traceback()}",
                        "send_beta_measurement - Error Mail"
                    )

        is_mail_ok = mail_sent_count > 0
        return {
            "status": "success" if is_mail_ok else "error",
            "sent": len(clean_emails),
            "mail_sent": mail_sent_count,
            "url": unique_url,
            "email_subject": subject,
            "email_html": html_body,
            "message": _(
                "El envío del correo de la encuesta de prueba fue exitoso."
                if is_mail_ok
                else "El envío del correo de la encuesta de prueba no fue exitoso."
            )
        }

    except Exception:
        frappe.log_error(frappe.get_traceback(), "send_beta_measurement")
        return {
            "status": "error",
            "mail_sent": 0,
            "message": _("El envío del correo de la encuesta de prueba no fue exitoso.")
        }