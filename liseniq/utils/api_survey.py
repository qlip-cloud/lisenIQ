import frappe
import json
import jwt
from time import time
from frappe.utils import now, md_to_html
from frappe.utils.data import get_datetime, add_to_date
from datetime import datetime, timezone
import pytz

from .constants import get_legal_modals_html

def generate_default_welcome_markdown(payload: dict) -> str:
    """
    Genera el mensaje de bienvenida por defecto en formato Markdown estructurado.
    Reemplaza las variables dinámicas de forma segura y ahora utiliza enlaces HTML con eventos onClick para abrir modales.
    """
    nombre_medicion = payload.get("nombre_medicion", "")
    numero_preguntas = payload.get("numero_preguntas", 0)
    
    # Validación segura del número de preguntas
    if not isinstance(numero_preguntas, int):
        try:
            numero_preguntas = int(numero_preguntas)
        except (ValueError, TypeError):
            numero_preguntas = 0

    # Usamos etiquetas HTML locales <a> apuntando a la función JS openIqModal
    markdown_template = f"""Gracias por dedicar unos minutos para responder esta medición. 
    
Tu opinión es muy importante y nos ayudará a comprender mejor la experiencia de las personas, identificar oportunidades de mejora y tomar decisiones basadas en información confiable.

Antes de comenzar, ten en cuenta lo siguiente:

- Consta de {numero_preguntas} preguntas.
- No existen respuestas correctas o incorrectas; responde con total sinceridad.
- La información será utilizada únicamente para los fines definidos por la organización.
- Antes de continuar, debes leer y aceptar los Términos y Condiciones y el Aviso de Privacidad relacionados con esta medición.

[ ] He leído y acepto el <a href="#" onclick="openIqModal(event, 'iqPrivacyModal')" style="text-decoration: underline; color: #007bff; font-weight: bold;">Aviso de Privacidad</a> y la <a href="#" onclick="openIqModal(event, 'iqPolicyModal')" style="text-decoration: underline; color: #007bff; font-weight: bold;">Política de Tratamiento de Datos</a> para participar en esta medición.

Cuando estés listo, haz clic en "Comenzar" para iniciar la medición."""

    return markdown_template

def _now_utc_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def _now_in_survey_tz_by_su_name(su_name: str) -> datetime:
    try:
        tz_name = (frappe.db.get_value("qp_IQ_Survey", {"su_name": su_name}, "su_timezone") or "UTC").strip()
        tz = pytz.timezone(tz_name)
    except Exception:
        tz = pytz.utc
    return datetime.now(tz)

def _get_cached_beta_preview(preview_id):
    if not preview_id:
        return None
    raw = frappe.cache().get_value(f"liseniq_beta_preview:{preview_id}")
    if not raw:
        return None
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return None
    if isinstance(raw, dict):
        return raw
    return None

@frappe.whitelist(allow_guest=True)
def get_public_survey(survey_name, token=None, dni=None):
  if dni and str(dni).strip().lower() in ["null", "none", "undefined", ""]:
      dni = None
      
  try:
    # Si es una Encuesta de Prueba efímera (aún no guardada en BD), servir el JSON directamente desde frappe.cache()
    if token and token != "Anonimo":
        secret = _get_jwt_secret()
        try:
            beta_payload = jwt.decode(token, secret, algorithms=["HS256"])
            if beta_payload.get("beta") and beta_payload.get("preview_id"):
                preview_data = _get_cached_beta_preview(beta_payload.get("preview_id"))
                if preview_data and preview_data.get("survey_json"):
                    return {
                        "survey_json": preview_data.get("survey_json"),
                        "theme_json": None,
                        "is_leadership": preview_data.get("is_leadership", 0)
                    }
        except Exception:
            pass

    survey_data = frappe.db.get_value("Survey", survey_name, ["survey_json", "theme_json"], as_dict=True)
    if not survey_data:
        frappe.throw("Encuesta no encontrada.")
        
    # Verificar si es una medición de Liderazgo (360) para aplicar cambios dinámicos de preguntas
    survey_doc = frappe.db.get_value("qp_IQ_Survey", {"su_name": survey_name}, ["name", "su_is_leadership", "su_owner"], as_dict=True)
    
    if survey_doc:
        survey_data["is_leadership"] = survey_doc.su_is_leadership
    
    if survey_doc and survey_doc.su_is_leadership:
        recipient = None
        is_beta = False
        beta_role = "Autoevaluación"
        
        # Intentar obtener el destinatario o el rol Beta por medio del token
        if token and token != "Anonimo":
            secret = _get_jwt_secret()
            try:
                payload = jwt.decode(token, secret, algorithms=["HS256"])
                is_beta = bool(payload.get("beta", False))
                beta_role = payload.get("role") or "Autoevaluación"
                rid = payload.get("rid")
                if not is_beta:
                    if rid:
                        recipient = frappe.db.get_value("qp_IQ_SurveyRecipient", rid, ["sr_evaluation_role", "sr_evaluating_to", "sr_contact"], as_dict=True)
                    else:
                        recipient = frappe.db.get_value("qp_IQ_SurveyRecipient", {"sr_token": token}, ["sr_evaluation_role", "sr_evaluating_to", "sr_contact"], as_dict=True)
            except Exception:
                pass
        
        # Si no hay token personalizado ni es Beta, buscar por DNI
        if not is_beta and not recipient and dni:
            contact_name = frappe.db.get_value("Contact", {"custom_document_number": dni, "custom_company": survey_doc.su_owner}, "name")
            if contact_name:
                recipients = frappe.get_all(
                    "qp_IQ_SurveyRecipient", 
                    filters={"sr_survey": survey_doc.name, "sr_contact": contact_name, "sr_status": ["!=", "Responded"]}, 
                    fields=["sr_evaluation_role", "sr_evaluating_to", "sr_contact"],
                    limit_page_length=1
                )
                if recipients:
                    recipient = recipients[0]
        
        should_use_others_statement = False
        eval_role = ""
        if is_beta:
            eval_role = (beta_role or "").strip()
            should_use_others_statement = (eval_role != "Autoevaluación")
        elif recipient:
            eval_role = (recipient.sr_evaluation_role or "").strip()
            is_auto = (eval_role == "Autoevaluación" and recipient.sr_evaluating_to == recipient.sr_contact)
            should_use_others_statement = not is_auto

        if should_use_others_statement:
            if True:
                parsed_json = json.loads(survey_data.survey_json)
                survey_questions = frappe.get_all("qp_IQ_SurveyQuestion", filters={"parent": survey_doc.name}, fields=["sq_question"])

                # Resolver roles válidos del catálogo measurement_roles (Colaborador, Par, Jefe)
                roles_catalog = frappe.db.get_value("qp_IQ_Catalog", {"ca_mnemonico": "measurement_roles"}, "name")
                valid_catalog_roles = set()
                if roles_catalog:
                    valid_catalog_roles = {
                        (r.co_label or "").strip().lower()
                        for r in frappe.get_all(
                            "qp_IQ_CatalogOptions",
                            filters={"co_catalog": roles_catalog, "co_is_active": 1},
                            fields=["co_label"]
                        )
                        if r.co_label
                    }
                eval_role_norm = eval_role.lower()
                is_peer_role = (eval_role_norm == "par")
                is_non_auto_collaborator = (eval_role_norm != "autoevaluación") and (
                    not valid_catalog_roles or eval_role_norm in valid_catalog_roles
                )

                q_dict = {}
                dont_know_questions = set()
                for sq in survey_questions:
                    q_info = frappe.db.get_value(
                        "qp_IQ_Question",
                        sq.sq_question,
                        ["qn_statement_others", "qn_type", "qp_dont_know", "qp_dont_know_scope"],
                        as_dict=True
                    )
                    if not q_info:
                        continue
                    if q_info.get("qn_statement_others"):
                        q_dict[sq.sq_question] = q_info.qn_statement_others

                    # Habilitar "No sabe / No responde" solo en Liderazgo (Likert / Likert Visual) según alcance y excluyendo Autoevaluación
                    if q_info.get("qp_dont_know") and q_info.get("qn_type"):
                        q_mnemonic = frappe.db.get_value("qp_IQ_QuestionType", q_info.qn_type, "qnt_mnemonico")
                        if q_mnemonic in ("scale_likert", "scale_emoji"):
                            dk_scope = (q_info.get("qp_dont_know_scope") or "Pares").strip()
                            if (dk_scope == "Pares" and is_peer_role) or (
                                dk_scope == "Todos los colaboradores" and is_non_auto_collaborator
                            ):
                                dont_know_questions.add(sq.sq_question)

                for page in parsed_json.get("pages", []):
                    for el in page.get("elements", []):
                        q_name = el.get("name")
                        if q_name in q_dict:
                            el["title"] = q_dict[q_name]
                        if q_name in dont_know_questions and isinstance(el.get("choices"), list):
                            has_dk = any(str(c.get("value")) == "0" for c in el["choices"] if isinstance(c, dict))
                            if not has_dk:
                                el["choices"].append({
                                    "text": "No sabe / No responde",
                                    "value": 0,
                                    "imageLink": "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
                                })

                survey_data["survey_json"] = json.dumps(parsed_json)
                
    return survey_data
  except Exception as e:
    frappe.log_error(frappe.get_traceback(), 'Error en get_public_survey')
    frappe.throw("No se pudo cargar la encuesta solicitada.")

@frappe.whitelist(allow_guest=True)
def save_survey_response(survey_name, response_data, user=None):
  try:
    data = json.loads(response_data)

    token_like = False
    if user and user != "Anonimo":
      if "." in user or len(user) > 140:
        token_like = True

    if token_like:
      data["__token"] = user
      user_to_store = "Anonimo"
    else:
      user_to_store = user or "Anonimo"
    
    new_response = frappe.get_doc({
        "doctype": "Survey Response",
        "survey": survey_name,
        "response_json": json.dumps(data),
        "user": user_to_store
    })
    
    new_response.insert(ignore_permissions=True)
    
    return {"status": "Ok", "message": "Respuesta guardada con éxito."}

  except Exception as e:
    frappe.log_error(frappe.get_traceback(), 'Error en save_survey_response')
    frappe.throw("Ocurrió un error al guardar tu respuesta.")

def _get_jwt_secret():
  return frappe.conf.get("liseniq_jwt_secret") or frappe.conf.get("encryption_key")

@frappe.whitelist(allow_guest=True)
def get_survey_is_anonymous(survey_name):
    is_anonymous = frappe.db.get_value("qp_IQ_Survey", {"su_name": survey_name}, "su_is_anonymous")
    return bool(is_anonymous)

@frappe.whitelist(allow_guest=True)
def validate_survey_link(survey_name, user=None, token=None, dni=None, uq=None):
  if dni and str(dni).strip().lower() in ["null", "none", "undefined", ""]:
      dni = None
      
  uq_flag = str(uq).lower() == "true"
  try:
    # Si viene un token de Encuesta de Prueba efímera, validar y responder desde caché sin exigir que exista en qp_IQ_Survey
    if token and token != "Anonimo":
        secret = _get_jwt_secret()
        try:
            beta_payload = jwt.decode(token, secret, algorithms=["HS256"])
            if beta_payload.get("beta"):
                preview_id = beta_payload.get("preview_id")
                if preview_id:
                    preview_data = _get_cached_beta_preview(preview_id)
                    if not preview_data:
                        return {"allow": False, "message": "El enlace de prueba ha expirado."}
                    beta_welcome_msg = preview_data.get("welcome_message") or ""
                    if "iqPrivacyModal" not in beta_welcome_msg:
                        beta_welcome_msg += get_legal_modals_html()
                    return {
                        "allow": True,
                        "is_beta": True,
                        "require_dni": False,
                        "survey_display_name": preview_data.get("name") or beta_payload.get("sur") or survey_name,
                        "welcome_subject": preview_data.get("welcome_subject"),
                        "welcome_message": beta_welcome_msg
                    }
        except jwt.ExpiredSignatureError:
            return {"allow": False, "message": "El enlace ha expirado."}
        except jwt.InvalidTokenError:
            return {"allow": False, "message": "Enlace inválido o expirado."}

    status_finished = frappe.get_value("qp_IQ_SurveyStatus", {"se_status": "Finalizada"}, "name")
    status_in_progress = frappe.get_value("qp_IQ_SurveyStatus", {"se_status": "En Progreso"}, "name")
    rs_responded = frappe.get_value("qp_IQ_RecipientStatus", {"rs_status": "Responded"}, "name") or "Responded"
    
    # Extraemos los campos su_term_subject y su_term_body para personalizar la pantalla de bienvenida
    survey_doc = frappe.db.get_value("qp_IQ_Survey", {"su_name": survey_name}, 
        ["name", "su_status", "su_start_date", "su_end_date", "su_is_leadership", "su_owner", "su_term_subject", "su_term_body", "su_default_welcome"], 
        as_dict=True)
        
    if not survey_doc:
         return {"allow": False, "message": "Encuesta no encontrada."}
         
    su_status = survey_doc.su_status
    su_start_date = survey_doc.su_start_date
    su_end_date = survey_doc.su_end_date
    survey_name_id = survey_doc.get("name")
    is_leadership = survey_doc.su_is_leadership
    
    # Determinar los valores de bienvenida
    welcome_subject = survey_doc.get("su_term_subject")
    welcome_message = survey_doc.get("su_term_body") or ""

    if survey_doc.get("su_default_welcome"):
        numero_preguntas = frappe.db.count("qp_IQ_SurveyQuestion", {"parent": survey_name_id}) if survey_name_id else 0
        payload = {
            "nombre_medicion": survey_name,
            "numero_preguntas": numero_preguntas
        }
        # Inyectar Asunto y Cuerpo transformando Markdown a HTML Nativo
        welcome_subject = f"¡Bienvenido/a a la medición {survey_name}!"
        raw_markdown = generate_default_welcome_markdown(payload)
        welcome_message = md_to_html(raw_markdown)

    # Añadir siempre la lógica y HTML de los modales para que estén disponibles
    # incluso si usan una plantilla personalizada que invoque los onClick
    if not welcome_message:
        welcome_message = "Bienvenido/a a la medición. Por favor, lee y acepta los términos y condiciones para poder iniciar. Tu participación es muy importante para nosotros."
    welcome_message += get_legal_modals_html()

    # Respuesta exitosa base incluyendo campos de bienvenida personalizados y los modales integrados
    success_response = {
        "allow": True, 
        "welcome_subject": welcome_subject, 
        "welcome_message": welcome_message
    }

    # Respaldo para tokens Beta asociados a una encuesta ya guardada en BD
    if token and token != "Anonimo":
        secret = _get_jwt_secret()
        try:
            beta_payload = jwt.decode(token, secret, algorithms=["HS256"])
            if beta_payload.get("beta"):
                if beta_payload.get("sur") and beta_payload.get("sur") != survey_name:
                    return {"allow": False, "message": "Enlace inválido o expirado."}
                success_response["is_beta"] = True
                success_response["require_dni"] = False
                return success_response
        except jwt.ExpiredSignatureError:
            return {"allow": False, "message": "El enlace ha expirado."}
        except jwt.InvalidTokenError:
            return {"allow": False, "message": "Enlace inválido o expirado."}

    if status_finished and su_status == status_finished:
      return {"allow": False, "message": "La medición ha finalizado."}
      
    if status_in_progress and su_status != status_in_progress:
      if su_start_date:
        start_date_str = get_datetime(su_start_date).strftime("%d/%m/%Y a las %H:%M")
        return {"allow": False, "message": f"Agradecemos tu interés. Esta medición iniciará el {start_date_str}. Te invitamos a regresar a partir de esa fecha para participar."}
      else:
        return {"allow": False, "message": "Agradecemos tu interés. La medición aún no ha iniciado. Te invitamos a regresar más adelante para participar."}
      
    now_local = _now_in_survey_tz_by_su_name(survey_name).replace(tzinfo=None)

    # Validación de inicio de la medición
    if su_start_date:
      if get_datetime(su_start_date) > now_local:
        start_date_str = get_datetime(su_start_date).strftime("%d/%m/%Y a las %H:%M")
        return {"allow": False, "message": f"Agradecemos tu interés. Esta medición iniciará el {start_date_str}. Te invitamos a regresar a partir de esa fecha para participar."}

    # Validación de finalización de la medición
    if su_end_date:
      if get_datetime(su_end_date) <= now_local:
        return {"allow": False, "message": "El enlace ha expirado."}

    if not token or token == "Anonimo":
      # Permitir acceso público si el DNI corresponde a un destinatario registrado
      if dni:
        if survey_name_id:
          recipient_exists = frappe.db.exists(
            "qp_IQ_SurveyRecipient",
            {"sr_survey": survey_name_id, "sr_contact": frappe.db.get_value("Contact", {"custom_document_number": dni}, "name")}
          )
          if recipient_exists:
            return success_response
      return success_response

    secret = _get_jwt_secret()
    try:
      payload = jwt.decode(token, secret, algorithms=["HS256"])
      rid = payload.get("rid")
      sur_claim = payload.get("sur")
      is_public = payload.get("public", False)

      if sur_claim != survey_name:
          return {"allow": False, "message": "Enlace inválido o expirado."}

      survey_end_date = survey_doc.su_end_date
      if survey_end_date:
          if get_datetime(survey_end_date) < now_local:
              return {"allow": False, "message": "El enlace ha expirado."}

      recipients_count = frappe.db.count("qp_IQ_SurveyRecipient", {"sr_survey": survey_name_id}) if survey_name_id else 0

      # Enlace público (genérico)
      if is_public:
        # Si hay destinatarios definidos para la medición, exigir validación por DNI
        if recipients_count > 0 and dni:
          survey_owner_company = survey_doc.su_owner
          if not survey_owner_company:
              return {"allow": False, "message": "No se pudo determinar la empresa propietaria de la encuesta."}

          contact_info = frappe.db.get_value(
              "Contact",
              {"custom_document_number": dni, "custom_company": survey_owner_company},
              ["name", "custom_company", "status"],
              as_dict=True
          )
          public_token = frappe.db.get_value("qp_IQ_Survey", {"su_name": survey_name}, "su_public_token")

          if not contact_info:
              return {"allow": False, "valid_dni": False, "message": "El DNI proporcionado no corresponde a un contacto registrado.", "redirect_register": True, "register_token": public_token}
          if contact_info.custom_company != survey_owner_company:
              return {"allow": False, "valid_dni": False, "message": "El DNI proporcionado no pertenece a un contacto válido para esta encuesta.", "redirect_register": True, "register_token": public_token}
          if contact_info.status not in ("Enabled", "Passive"):
              return {"allow": False, "valid_dni": False, "message": "El contacto no está activo para responder esta encuesta.", "redirect_register": True, "register_token": public_token}

          recipient_exists = frappe.db.exists(
              "qp_IQ_SurveyRecipient",
              {"sr_survey": survey_name_id, "sr_contact": contact_info.name}
          )
          if recipient_exists:
              return success_response
          else:
              return {"allow": False, "valid_dni": False, "message": "No está habilitado para responder esta encuesta."}

        return success_response

      if not rid:
          public_token = frappe.db.get_value("qp_IQ_Survey", {"su_name": survey_name}, "su_public_token")
          if not dni:
              return {"allow": False, "redirect_register": True, "message": "Debe identificarse para responder esta encuesta.", "register_token": public_token}
              
          survey_owner_company = survey_doc.su_owner
          if not survey_owner_company:
              return {"allow": False, "message": "No se pudo determinar la empresa propietaria de la encuesta."}

          contact_info = frappe.db.get_value(
              "Contact",
              {"custom_document_number": dni, "custom_company": survey_owner_company},
              ["name", "custom_company", "status"],
              as_dict=True
          )

          if not contact_info:
              return {"allow": False, "valid_dni": False, "message": "El DNI proporcionado no corresponde a un contacto registrado.", "redirect_register": True, "register_token": public_token}
          if contact_info.custom_company != survey_owner_company:
              return {"allow": False, "valid_dni": False, "message": "El DNI proporcionado no pertenece a un contacto válido para esta encuesta.", "redirect_register": True, "register_token": public_token}
          if contact_info.status not in ("Enabled", "Passive"):
              return {"allow": False, "valid_dni": False, "message": "El contacto no está activo para responder esta encuesta.", "redirect_register": True, "register_token": public_token}

          contact_name = contact_info.name
          if contact_name and survey_name_id:
              recipient_exists = frappe.db.exists(
                  "qp_IQ_SurveyRecipient",
                  {"sr_survey": survey_name_id, "sr_contact": contact_name}
              )
              if not recipient_exists:
                  return {"allow": False, "valid_dni": False, "message": "No está habilitado para responder esta encuesta."}

              existing_response_by_contact = frappe.db.exists(
                  "Survey Response",
                  {"survey": survey_name, "user": contact_name}
              )
              # Evitar validación directa de completado por nombre/dni si es liderazgo
              if existing_response_by_contact and not is_leadership:
                  return {"allow": False, "message": "Esta encuesta ya fue completada. Gracias por tu participación."}

              existing_recipient = frappe.db.exists(
                  "qp_IQ_SurveyRecipient",
                  {"sr_survey": survey_name_id, "sr_contact": contact_name, "sr_status": rs_responded}
              )
              if existing_recipient and not is_leadership:
                  return {"allow": False, "message": "Esta encuesta ya fue completada. Gracias por tu participación."}

          existing_response = frappe.db.exists(
              "Survey Response",
              {"survey": survey_name, "user": dni}
          )
          if existing_response and not is_leadership:
              return {"allow": False, "message": "Esta encuesta ya fue completada con el DNI proporcionado. Gracias por tu participación."}

      recipient = None
      if rid:
        recipient = frappe.db.get_value(
          "qp_IQ_SurveyRecipient", rid, ["name", "sr_status", "sr_survey", "sr_contact"], as_dict=True
        )
      if not recipient:
        recipient = frappe.db.get_value(
          "qp_IQ_SurveyRecipient", {"sr_token": token}, ["name", "sr_status", "sr_survey", "sr_contact"], as_dict=True
        )

      if rid and not recipient:
        return {"allow": False, "message": "Este enlace ya no es válido. El destinatario fue removido de la medición."}

      if recipient:
        if recipient.get("sr_contact"):
            contact_status = frappe.db.get_value("Contact", recipient.sr_contact, "status")
            if contact_status and contact_status not in ("Enabled", "Passive"):
                return {"allow": False, "message": "El contacto no está activo para responder esta encuesta."}

            dni_from_contact = frappe.db.get_value("Contact", recipient.sr_contact, "custom_document_number")
            if dni_from_contact and not is_leadership:
                existing_response = frappe.db.exists(
                    "Survey Response",
                    {"survey": survey_name, "user": dni_from_contact}
                )
                if existing_response:
                    return {"allow": False, "message": "Esta encuesta ya fue completada con el DNI proporcionado. Gracias por tu participación."}

        su_name_of_recipient = frappe.db.get_value("qp_IQ_Survey", recipient.sr_survey, "su_name")
        if su_name_of_recipient != survey_name:
          return {"allow": False, "message": "Enlace inválido o expirado."}
        if recipient.sr_status == rs_responded:
          return {"allow": False, "message": "Esta encuesta ya fue completada. Gracias por tu participación."}

      return success_response

    except jwt.ExpiredSignatureError:
      return {"allow": False, "message": "El enlace ha expirado."}
    except jwt.InvalidTokenError:
      return {"allow": False, "message": "Enlace inválido o expirado."}
  except Exception:
    frappe.log_error(frappe.get_traceback(), "Error en validate_survey_link")
    return {"allow": True}
  except jwt.InvalidTokenError:
    return {"allow": False, "message": "Enlace inválido o expirado."}

@frappe.whitelist(allow_guest=True)
def get_survey_route_for_public_link(token, dni=None):
    if dni and str(dni).strip().lower() in ["null", "none", "undefined", ""]:
        dni = None
        
    if not token:
        return {"error": "Token no proporcionado."}

    secret = _get_jwt_secret()
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"])
    except (jwt.ExpiredSignatureError, jwt.InvalidTokenError):
        return {"error": "El enlace ha expirado o no es válido."}

    survey_name = payload.get("sur")
    rid = payload.get("rid")
    is_beta = bool(payload.get("beta", False))
    
    if not survey_name:
        return {"error": "Token de encuesta inválido."}

    if is_beta:
        if payload.get("preview_id"):
            return {"route": "encuesta-de-prueba", "is_leadership": False, "has_rid": True, "is_beta": True}
        web_form_route = frappe.db.get_value("Web Form", {"title": survey_name}, "route") or "encuesta-de-prueba"
        return {"route": web_form_route, "is_leadership": False, "has_rid": True, "is_beta": True}

    status_finished = frappe.get_value("qp_IQ_SurveyStatus", {"se_status": "Finalizada"}, "name")
    status_in_progress = frappe.get_value("qp_IQ_SurveyStatus", {"se_status": "En Progreso"}, "name")
    su_doc = frappe.db.get_value(
        "qp_IQ_Survey", {"su_name": survey_name}, ["name", "su_status", "su_start_date", "su_end_date", "su_is_leadership", "su_owner"], as_dict=True
    )
    if not su_doc:
        return {"error": "Encuesta no encontrada."}
        
    if status_finished and su_doc.su_status == status_finished:
        return {"error": "El enlace ha expirado o la medición ha finalizado."}

    if status_in_progress and su_doc.su_status != status_in_progress:
        if su_doc.su_start_date:
            start_date_str = get_datetime(su_doc.su_start_date).strftime("%d/%m/%Y a las %H:%M")
            return {"error": f"Agradecemos tu interés. Esta medición iniciará el {start_date_str}. Te invitamos a regresar a partir de esa fecha para participar."}
        else:
            return {"error": "Agradecemos tu interés. La medición aún no ha iniciado. Te invitamos a regresar más adelante para participar."}

    now_local = _now_in_survey_tz_by_su_name(survey_name).replace(tzinfo=None)

    if su_doc.su_start_date:
        if get_datetime(su_doc.su_start_date) > now_local:
            start_date_str = get_datetime(su_doc.su_start_date).strftime("%d/%m/%Y a las %H:%M")
            return {"error": f"Agradecemos tu interés. Esta medición iniciará el {start_date_str}. Te invitamos a regresar a partir de esa fecha para participar."}

    if su_doc.su_end_date:
        if get_datetime(su_doc.su_end_date) <= now_local:
            return {"error": "El enlace ha expirado."}

    web_form_route = frappe.db.get_value("Web Form", {"title": survey_name}, "route")
    if not web_form_route:
        return {"error": "No se encontró el formulario para la encuesta."}
        
    if not su_doc.su_is_leadership:
        return {"route": web_form_route, "is_leadership": False, "has_rid": bool(rid)}
        
    # Es medición de Liderazgo (360), buscamos al evaluador
    contact_name = None
    
    # Si tenemos rid, es un enlace personalizado y obtenemos el evaluador directamente
    if rid:
        contact_name = frappe.db.get_value("qp_IQ_SurveyRecipient", rid, "sr_evaluating_to")
        if not contact_name:
            contact_name = frappe.db.get_value("qp_IQ_SurveyRecipient", rid, "sr_contact")
            
    # Si no es personalizado pero hay DNI, buscamos el contacto por su DNI
    if not contact_name and dni:
        contact_name = frappe.db.get_value("Contact", {"custom_document_number": dni, "custom_company": su_doc.su_owner}, "name")
        if not contact_name:
            # En lugar de frappe.throw(), devolvemos un JSON con el error para manejarlo limpiamente en JS
            return {"error": "El DNI proporcionado no corresponde a un contacto registrado."}
            
    # Si no hay ni DNI ni RID, es un enlace genérico y se debe solicitar DNI obligatoriamente en el formulario
    if not contact_name:
        return {"require_dni": True, "is_leadership": True}
        
    rs_responded = frappe.get_value("qp_IQ_RecipientStatus", {"rs_status": "Responded"}, "name") or "Responded"
    
    # Buscamos todas las evaluaciones asignadas a este evaluador
    recipients = frappe.get_all(
        "qp_IQ_SurveyRecipient", 
        filters={"sr_survey": su_doc.name, "sr_evaluating_to": contact_name, "sr_status": ["!=", rs_responded]}, 
        fields=["name", "sr_evaluation_role", "sr_evaluating_to", "sr_contact"]
    )
    
    if not recipients:
        return {"is_completed": True, "message": "Has completado todas tus evaluaciones. ¡Gracias por tu participación!"}
        
    evaluations = []
    for r in recipients:
        c_data = frappe.db.get_value("Contact", r.sr_contact, ["first_name", "last_name"], as_dict=True)
        if c_data:
            evaluatee_name = f"{(c_data.first_name or '').strip()} {(c_data.last_name or '').strip()}".strip()
        else:
            evaluatee_name = r.sr_contact
            
        # Generar un token con el Recipient ID embebido para aperturar esa evaluación específica
        eval_payload = {
            "sur": survey_name,
            "rid": r.name,
            "iat": int(time()),
        }
        eval_token = jwt.encode(eval_payload, secret, algorithm="HS256")
        if isinstance(eval_token, bytes):
            eval_token = eval_token.decode("utf-8")
            
        is_auto = (r.sr_evaluation_role == "Autoevaluación" and r.sr_evaluating_to == r.sr_contact)
        
        evaluations.append({
            "id": r.name,
            "role": r.sr_evaluation_role or "Evaluador",
            "evaluatee_name": evaluatee_name,
            "is_auto": is_auto,
            "token": eval_token
        })
        
    return {"route": web_form_route, "is_leadership": True, "evaluations": evaluations}

def generate_public_link_for_survey_hook(doc, method):

    if doc.su_custom_generate_public_link:
        original_ignore_permissions = frappe.flags.ignore_permissions
        frappe.flags.ignore_permissions = True
        try:
            if generate_public_link_for_survey(doc, method):
                frappe.db.set_value(doc.doctype, doc.name, {
                    "su_public_link": doc.su_public_link,
                    "su_public_token": doc.su_public_token,
                    "su_public_link_created_on": doc.su_public_link_created_on,
                    "su_public_link_created_by": doc.su_public_link_created_by,
                    "su_custom_generate_public_link": 0
                })
            else:
                pass
        finally:
            frappe.flags.ignore_permissions = original_ignore_permissions
    else:
        pass

def generate_public_link_for_survey(doc, method):
    modified = False
    if not doc.su_public_link:
        web_form_route = frappe.db.get_value("Web Form", {"title": doc.su_name}, "route")
        if not web_form_route:
            frappe.log_error(f"No se encontró Web Form para la encuesta {doc.su_name}", "generate_public_link_for_survey")
            return modified

        secret = frappe.conf.get("liseniq_jwt_secret") or frappe.conf.get("encryption_key")
        if not secret:
            frappe.log_error("No se encontró 'liseniq_jwt_secret' ni 'encryption_key' para firmar JWT.", "generate_public_link_for_survey")
            return modified

        payload = {
            "sur": doc.su_name,
            "iat": int(time()),
        }

        if doc.su_is_anonymous:
            payload["public"] = True

        try:
            token = jwt.encode(payload, secret, algorithm="HS256")
            if isinstance(token, bytes):
                token = token.decode("utf-8")
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Error generando JWT para enlace público")
            return modified

        if doc.su_is_anonymous:
            base_url = frappe.utils.get_url(web_form_route)
            unique_url = f"{base_url}?new=1"
        else:
            base_url = frappe.utils.get_url('/iq-register')
            unique_url = f"{base_url}?token={token}&uq=true"

        doc.su_public_link = unique_url
        doc.su_public_token = token
        doc.su_public_link_created_on = now()
        doc.su_public_link_created_by = frappe.session.user
        
        if hasattr(doc, 'su_custom_generate_public_link'):
            doc.su_custom_generate_public_link = 0
        
        modified = True
    
    return modified