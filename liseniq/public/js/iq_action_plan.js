// Módulo frontend de Gestión de Mejoras (Action Plans) - Listen AIQ

const API_BASE = "liseniq.www.iq-action-plan.index";
const DEBOUNCE_DELAY_MS = 300;
const DEFAULT_SCALE_MIN = 1;
const DEFAULT_SCALE_MAX = 5;
const NO_SCORE_MESSAGE =
    "No hay un resultado disponible para este elemento en la medición seleccionada. Puedes elegir otro alcance, usar una meta cualitativa o dejarla sin meta.";

let scopeRequestSeq = 0;
let activeResponsiblePicker = null;

const state = {
    activeView: "dashboard",
    company: "",
    kpis: {
        active_plans: 0,
        finished_plans: 0,
        achieved_goals: 0,
        pending_eval_goals: 0,
        pending_tasks: 0,
        overdue_tasks: 0,
        total_plans: 0,
    },
    items: [],
    filterOptions: {
        statuses: [],
        goal_statuses: [],
        categories: [],
        priorities: [],
        scope_types: [],
        task_statuses: [],
        goal_types: ["Cuantitativa", "Cualitativa"],
        responsibles: [],
        surveys: [],
        years: [],
    },
    filters: {
        search: "",
        status: "",
        goal_status: "",
        responsible: "",
        category: "",
        priority: "",
        origin_survey: "",
        year: "",
    },
    wizard: {
        step: 1,
        isEdit: false,
        planId: "",
        ap_status: "",
        ap_name: "",
        ap_category: "",
        ap_objective: "",
        ap_description: "",
        ap_priority: "",
        ap_responsible: "",
        ap_start_date: "",
        ap_target_date: "",
        ap_origin_survey: "",
        ap_scope_type: "",
        ap_topic: "",
        ap_topic_label: "",
        ap_dimension: "",
        ap_dimension_label: "",
        ap_question: "",
        ap_question_label: "",
        ap_scope_label: "",
        has_valid_score: true,
        score_error_message: "",
        ap_goal_type: "",
        ap_qualitative_goal: "",
        ap_initial_score: 0,
        ap_target_score: 4.5,
        ap_scale_min: DEFAULT_SCALE_MIN,
        ap_scale_max: DEFAULT_SCALE_MAX,
        tasks: [],
        scopeCatalog: {
            topics: [],
            allTopics: [],
            dimensions: [],
            allDimensions: [],
            questions: [],
            allQuestions: [],
        },
    },
    currentDetail: null,
    openNoteTaskNames: new Set(),
};

// Escapa caracteres HTML para prevenir XSS
function escapeHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

// Normaliza texto sin tildes para búsquedas rápidas de responsables
function normalizeSearchText(str) {
    return String(str || "")
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .trim();
}

// Retrasa la ejecución de una función para entradas de búsqueda
function debounce(fn, delay = DEBOUNCE_DELAY_MS) {
    let timerId = null;
    return function (...args) {
        if (timerId) clearTimeout(timerId);
        timerId = setTimeout(() => fn.apply(this, args), delay);
    };
}

/**
 * Invoca métodos @frappe.whitelist() en index.py usando frappe.call
 * o fetch nativo como respaldo con token CSRF.
 */
async function callBackend(methodName, args = {}, httpMethod = "POST") {
    const fullMethod = `${API_BASE}.${methodName}`;
    if (window.frappe && typeof window.frappe.call === "function") {
        return new Promise((resolve, reject) => {
            window.frappe.call({
                method: fullMethod,
                args,
                type: httpMethod,
                callback: (r) => resolve(r && r.message !== undefined ? r.message : null),
                error: (err) => reject(err),
            });
        });
    }

    const headers = {
        Accept: "application/json",
        "Content-Type": "application/json",
        "X-Frappe-CSRF-Token": (window.frappe && window.frappe.csrf_token) || "",
    };

    let url = `/api/method/${fullMethod}`;
    const fetchOpts = { method: httpMethod, headers, credentials: "same-origin" };
    if (httpMethod === "GET") {
        const qs = new URLSearchParams();
        Object.entries(args).forEach(([k, v]) => {
            qs.set(k, typeof v === "object" ? JSON.stringify(v) : String(v ?? ""));
        });
        url += `?${qs.toString()}`;
    } else {
        fetchOpts.body = JSON.stringify(args);
    }

    const res = await fetch(url, fetchOpts);
    if (!res.ok) throw new Error(`Error HTTP ${res.status}`);
    const json = await res.json();
    return json.message;
}

// Muestra alerta en la barra de notificación global de Listen AIQ
function showNotification(message, type = "error") {
    const bar = document.getElementById("global-notification-bar");
    const msgSpan = document.getElementById("global-notification-message");
    if (bar) {
        if (msgSpan) msgSpan.textContent = message;
        else bar.textContent = message;
        bar.classList.remove("notification-success", "notification-error");
        bar.classList.add(type === "success" ? "notification-success" : "notification-error", "show");
        setTimeout(() => bar.classList.remove("show"), 4200);
    } else if (window.frappe && typeof window.frappe.show_alert === "function") {
        window.frappe.show_alert({ message, indicator: type === "success" ? "green" : "red" });
    }
}

// Lee el JSON precargado en el DOM por get_context
function loadPreloadedContext() {
    const preloadEl = document.getElementById("ap-preloaded-data");
    if (!preloadEl) return;

    state.company = preloadEl.dataset.company || "";

    try {
        const dashboard = JSON.parse(preloadEl.dataset.dashboard || "{}");
        if (dashboard.kpis) state.kpis = { ...state.kpis, ...dashboard.kpis };
        if (Array.isArray(dashboard.items)) state.items = dashboard.items;
    } catch (e) {
        console.error("[iq_action_plan] Error al parsear dashboard inicial:", e);
    }

    try {
        const opts = JSON.parse(preloadEl.dataset.filterOptions || "{}");
        state.filterOptions = { ...state.filterOptions, ...opts };
    } catch (e) {
        console.error("[iq_action_plan] Error al parsear filterOptions:", e);
    }
}

// Rellena un elemento <select> con strings u objetos {id, label}
function populateSelect(selectId, items, defaultLabel = null, preserveSelection = true) {
    const selectEl = document.getElementById(selectId);
    if (!selectEl) return;

    const currentVal = preserveSelection ? selectEl.value : "";
    const html = [];
    if (defaultLabel !== null) {
        html.push(`<option value="">${escapeHtml(defaultLabel)}</option>`);
    }

    if (Array.isArray(items)) {
        items.forEach((item) => {
            if (item && typeof item === "object") {
                html.push(
                    `<option value="${escapeHtml(item.id)}">${escapeHtml(item.label || item.id)}</option>`
                );
            } else if (item !== null && item !== undefined && String(item).trim() !== "") {
                html.push(`<option value="${escapeHtml(item)}">${escapeHtml(item)}</option>`);
            }
        });
    }

    selectEl.innerHTML = html.join("");
    if (currentVal && Array.from(selectEl.options).some((opt) => opt.value === currentVal)) {
        selectEl.value = currentVal;
    }
}

// Obtiene el ID de una opción del catálogo (compatible con string o {id, label})
function getOptionId(optionItem) {
    if (!optionItem) return "";
    if (typeof optionItem === "object") return optionItem.id || "";
    return String(optionItem);
}

// Resuelve el ID de categoría a partir de su name o qnc_category
function resolveCategoryValue(rawCategory) {
    if (!rawCategory) return "";
    const categories = state.filterOptions.categories || [];
    for (let i = 0; i < categories.length; i += 1) {
        const item = categories[i];
        if (item && typeof item === "object") {
            if (item.id === rawCategory || item.label === rawCategory) {
                return item.id;
            }
        } else if (item === rawCategory) {
            return String(item);
        }
    }
    return rawCategory;
}

// Obtiene la etiqueta legible (dt_title, qnc_category o qn_statement) de un catálogo a partir de su ID
function findLabelById(list, id) {
    if (!id) return "-";
    const match = (list || []).find((item) => {
        if (item && typeof item === "object") {
            return item.id === id || item.label === id;
        }
        return String(item) === String(id);
    });
    if (!match) return id;
    return typeof match === "object" ? match.label || match.id : String(match);
}

// Formatea un puntaje numérico a 2 decimales (ej. 4.19)
function formatScoreValue(val) {
    const num = Number(val ?? 0);
    if (Number.isNaN(num)) return "0.00";
    return num.toFixed(2);
}

// Calcula el incremento en puntos y porcentaje respecto al resultado actual
function formatIncrementWithPct(initialScore, targetScore) {
    const initial = Number(initialScore || 0);
    const target = Number(targetScore || 0);
    const diff = Number((target - initial).toFixed(2));
    const sign = diff >= 0 ? "+" : "";
    const diffStr = `${sign}${diff.toFixed(2)}`;
    if (initial > 0) {
        const pct = ((target - initial) / initial) * 100;
        const pctSign = pct >= 0 ? "+" : "";
        return {
            diff,
            diffStr,
            pctStr: `${pctSign}${pct.toFixed(1)}%`,
            combined: `${diffStr} (${pctSign}${pct.toFixed(1)}%)`,
        };
    }
    return {
        diff,
        diffStr,
        pctStr: "0.0%",
        combined: `${diffStr} (0.0%)`,
    };
}

// Renderiza las opciones filtradas dentro del popover de responsables
function renderResponsiblePopoverList(queryText, selectedId) {
    const listEl = document.getElementById("ap-resp-popover-list");
    if (!listEl) return;

    const responsibles = state.filterOptions.responsibles || [];
    const normQuery = normalizeSearchText(queryText);

    const filtered = normQuery
        ? responsibles.filter(
              (r) =>
                  normalizeSearchText(r.label).includes(normQuery) ||
                  normalizeSearchText(r.email).includes(normQuery) ||
                  normalizeSearchText(r.id).includes(normQuery)
          )
        : responsibles;

    if (filtered.length === 0) {
        listEl.innerHTML = `<div class="ap-combobox-empty">Sin coincidencias</div>`;
        return;
    }

    listEl.innerHTML = filtered
        .slice(0, 200)
        .map(
            (r) => `
                <div
                    class="ap-combobox-option ${r.id === selectedId ? "active" : ""}"
                    role="option"
                    aria-selected="${r.id === selectedId ? "true" : "false"}"
                    data-resp-id="${escapeHtml(r.id)}"
                    data-resp-label="${escapeHtml(r.label)}">
                    ${escapeHtml(r.label)}
                </div>
            `
        )
        .join("");
}

// Posiciona el popover flotante debajo (o arriba si no hay espacio) del botón disparador
function positionResponsiblePopover(triggerEl) {
    const popoverEl = document.getElementById("ap-resp-popover");
    if (!popoverEl || !triggerEl) return;

    const rect = triggerEl.getBoundingClientRect();
    const popWidth = Math.max(rect.width, 250);
    popoverEl.style.width = `${popWidth}px`;

    const popHeight = popoverEl.offsetHeight || 260;
    const spaceBelow = window.innerHeight - rect.bottom - 12;
    const spaceAbove = rect.top - 12;

    let topPos = rect.bottom + 6;
    if (spaceBelow < popHeight && spaceAbove > spaceBelow) {
        topPos = Math.max(12, rect.top - popHeight - 6);
    }

    let leftPos = rect.left;
    if (leftPos + popWidth > window.innerWidth - 12) {
        leftPos = Math.max(12, window.innerWidth - popWidth - 12);
    }

    popoverEl.style.top = `${topPos}px`;
    popoverEl.style.left = `${leftPos}px`;
}

// Cierra el popover flotante de responsables
function closeResponsiblePopover() {
    const popoverEl = document.getElementById("ap-resp-popover");
    if (popoverEl) popoverEl.classList.add("d-none");

    if (activeResponsiblePicker && activeResponsiblePicker.triggerEl) {
        activeResponsiblePicker.triggerEl.classList.remove("is-open");
        activeResponsiblePicker.triggerEl.setAttribute("aria-expanded", "false");
    }
    activeResponsiblePicker = null;
}

// Abre (o alterna) el popover flotante de responsables anclado a un disparador
function openResponsiblePopover(triggerEl, selectedId, onSelect) {
    const popoverEl = document.getElementById("ap-resp-popover");
    const searchEl = document.getElementById("ap-resp-popover-search");
    if (!popoverEl || !searchEl || !triggerEl) return;

    if (activeResponsiblePicker && activeResponsiblePicker.triggerEl === triggerEl) {
        closeResponsiblePopover();
        return;
    }

    closeResponsiblePopover();

    activeResponsiblePicker = { triggerEl, selectedId, onSelect };
    triggerEl.classList.add("is-open");
    triggerEl.setAttribute("aria-expanded", "true");

    searchEl.value = "";
    renderResponsiblePopoverList("", selectedId);
    popoverEl.classList.remove("d-none");
    positionResponsiblePopover(triggerEl);
    searchEl.focus();
}

// Actualiza el texto mostrado en el botón disparador del responsable del Plan (Paso 1)
function updatePlanResponsibleTriggerUI(respId) {
    const labelEl = document.getElementById("wiz-responsible-label");
    const hiddenEl = document.getElementById("wiz-responsible");
    if (hiddenEl) hiddenEl.value = respId || "";
    if (!labelEl) return;

    if (respId) {
        labelEl.textContent = findLabelById(state.filterOptions.responsibles, respId);
        labelEl.classList.remove("is-placeholder");
    } else {
        labelEl.textContent = "Asignar responsable";
        labelEl.classList.add("is-placeholder");
    }
}

// Inicializa las listas desplegables de filtros, asistente y detalle desde los catálogos del backend
function renderFilterCatalogs() {
    const opts = state.filterOptions;
    populateSelect("ap-filter-status", opts.statuses, "Todos");
    populateSelect("ap-filter-goal-status", opts.goal_statuses, "Todas");
    populateSelect("ap-filter-responsible", opts.responsibles, "Todos");
    populateSelect("ap-filter-category", opts.categories, "Todas");
    populateSelect("ap-filter-priority", opts.priorities, "Todas");
    populateSelect("ap-filter-survey", opts.surveys, "Todas");
    populateSelect("ap-filter-year", opts.years, "Todos");

    populateSelect("wiz-category", opts.categories, null);
    populateSelect("wiz-priority", opts.priorities, null);
    populateSelect("wiz-scope-type", opts.scope_types, "Sin especificar (opcional)");
    populateSelect("wiz-survey", opts.surveys, "Seleccionar medición...");

    const detStatusItems = (opts.statuses || []).map((st) => {
        const id = getOptionId(st);
        const label = typeof st === "object" ? st.label || st.id : st;
        return { id, label: `Estado: ${label}` };
    });
    populateSelect("det-change-status", detStatusItems, null);
}

// Renderiza los contadores de las 6 tarjetas KPI
function renderKpis() {
    const k = state.kpis || {};
    const map = {
        "kpi-active-plans": k.active_plans ?? 0,
        "kpi-finished-plans": k.finished_plans ?? 0,
        "kpi-achieved-goals": k.achieved_goals ?? 0,
        "kpi-pending-eval-goals": k.pending_eval_goals ?? 0,
        "kpi-pending-tasks": k.pending_tasks ?? 0,
        "kpi-overdue-tasks": k.overdue_tasks ?? 0,
    };

    Object.entries(map).forEach(([id, val]) => {
        const el = document.getElementById(id);
        if (el) el.textContent = Number(val || 0).toLocaleString("es-ES");
    });

    document.querySelectorAll(".ap-kpi-card[data-kpi-filter]").forEach((card) => {
        const key = card.dataset.kpiFilter;
        const val = card.dataset.kpiValue;
        card.classList.toggle("ap-kpi-card--active", state.filters[key] === val);
    });
}

// Clases semánticas para píldoras de prioridad, estado y meta
function getPriorityPillClass(priority) {
    switch (priority) {
        case "Crítica":
        case "Alta":
            return "ap-pill-priority--high";
        case "Media":
            return "ap-pill-priority--medium";
        case "Baja":
        default:
            return "ap-pill-priority--low";
    }
}

function getStatusPillClass(status) {
    switch (status) {
        case "En ejecución":
            return "ap-pill-status--active";
        case "Finalizado":
            return "ap-pill-status--finished";
        case "Cancelado":
            return "ap-pill-status--cancelled";
        case "Borrador":
        default:
            return "ap-pill-status--draft";
    }
}

function getGoalPillClass(goalStatus) {
    switch (goalStatus) {
        case "Meta alcanzada":
            return "ap-pill-goal--achieved";
        case "Meta parcialmente alcanzada":
            return "ap-pill-goal--partial";
        case "Meta no alcanzada":
            return "ap-pill-goal--failed";
        case "Pendiente de evaluación":
        default:
            return "ap-pill-goal--pending";
    }
}

// Verifica si algún filtro tiene valor activo
function hasActiveFilters() {
    return Object.values(state.filters).some((v) => String(v || "").trim() !== "");
}

// Renderiza las filas de la tabla principal incluyendo la columna Alcance
function renderPlansTable() {
    const tbody = document.getElementById("ap-table-body");
    const tableContainer = document.getElementById("ap-table-container");
    const emptyState = document.getElementById("ap-empty-state");
    const emptyClearBtn = document.getElementById("btn-empty-clear-filters");
    const resetFiltersBtn = document.getElementById("btn-reset-filters");
    const counterEl = document.getElementById("ap-results-counter");

    if (!tbody || !tableContainer || !emptyState) return;

    const items = Array.isArray(state.items) ? state.items : [];
    const count = items.length;
    const activeFilters = hasActiveFilters();

    if (counterEl) {
        counterEl.textContent = count === 1 ? "1 resultado" : `${count} resultados`;
    }
    if (resetFiltersBtn) {
        resetFiltersBtn.classList.toggle("d-none", !activeFilters);
    }

    if (count === 0) {
        tbody.innerHTML = "";
        tableContainer.classList.add("d-none");
        emptyState.classList.remove("d-none");
        if (emptyClearBtn) emptyClearBtn.classList.toggle("d-none", !activeFilters);
        return;
    }

    emptyState.classList.add("d-none");
    tableContainer.classList.remove("d-none");

    tbody.innerHTML = items
        .map((plan) => {
            const docname = escapeHtml(plan.name);
            const planName = escapeHtml(plan.ap_name || plan.name);
            const surveyName = escapeHtml(plan.origin_survey_name || "-");
            const scopeType = escapeHtml(plan.ap_scope_type || "General");
            const scopeLabel = escapeHtml(plan.ap_scope_label || "-");
            const responsibleName = escapeHtml(plan.responsible_name || "-");
            const rawCategoryLabel =
                plan.category_name ||
                findLabelById(state.filterOptions.categories, plan.ap_category) ||
                plan.ap_category ||
                "-";
            const category = escapeHtml(rawCategoryLabel);
            const priority = escapeHtml(plan.ap_priority || "Media");
            const status = escapeHtml(plan.ap_status || "Borrador");
            const goalStatus = escapeHtml(plan.ap_goal_status || "Pendiente de evaluación");
            const pct = Math.max(0, Math.min(100, Math.round(Number(plan.ap_progress_pct || 0))));
            const targetDate = escapeHtml(plan.ap_target_date_formatted || "-");

            return `
                <tr class="ap-table-row" data-plan-name="${docname}" tabindex="0" role="button" aria-label="Abrir plan ${planName}">
                    <td class="ap-cell-plan">
                        <div class="ap-plan-primary">${planName}</div>
                        <div class="ap-plan-secondary">${surveyName}</div>
                    </td>
                    <td class="ap-cell-scope">
                        <div class="ap-scope-badge-type">${scopeType}</div>
                        <div class="ap-plan-secondary" title="${scopeLabel}">${scopeLabel}</div>
                    </td>
                    <td class="ap-cell-text">${responsibleName}</td>
                    <td class="ap-cell-text">${category}</td>
                    <td>
                        <span class="ap-pill-priority ${getPriorityPillClass(plan.ap_priority)}">${priority}</span>
                    </td>
                    <td>
                        <span class="ap-pill-status ${getStatusPillClass(plan.ap_status)}">
                            <span class="ap-status-dot"></span>${status}
                        </span>
                    </td>
                    <td>
                        <span class="ap-pill-goal ${getGoalPillClass(plan.ap_goal_status)}">${goalStatus}</span>
                    </td>
                    <td class="ap-cell-progress">
                        <div class="ap-inline-progress">
                            <div class="ap-inline-bar-track">
                                <div class="ap-inline-bar-fill" style="width: ${pct}%;"></div>
                            </div>
                            <span class="ap-inline-bar-pct">${pct}%</span>
                        </div>
                    </td>
                    <td class="ap-cell-date">${targetDate}</td>
                </tr>
            `;
        })
        .join("");
}

// Consulta KPIs y planes actualizados aplicando los filtros activos
async function fetchDashboardData() {
    const loader = document.getElementById("ap-loading-state");
    const tableContainer = document.getElementById("ap-table-container");
    if (loader) loader.classList.remove("d-none");
    if (tableContainer) tableContainer.classList.add("ap-table-loading");

    try {
        const data = await callBackend(
            "get_action_plans_dashboard",
            { filters: state.filters },
            "GET"
        );
        if (data) {
            if (data.kpis) state.kpis = { ...state.kpis, ...data.kpis };
            if (Array.isArray(data.items)) state.items = data.items;
            renderKpis();
            renderPlansTable();
        }
    } catch (err) {
        console.error("[iq_action_plan] Error filtrando planes:", err);
        showNotification("No fue posible actualizar el listado de planes.", "error");
    } finally {
        if (loader) loader.classList.add("d-none");
        if (tableContainer) tableContainer.classList.remove("ap-table-loading");
    }
}

// Limpia todos los filtros y recarga el listado
function resetAllFilters() {
    state.filters = {
        search: "",
        status: "",
        goal_status: "",
        responsible: "",
        category: "",
        priority: "",
        origin_survey: "",
        year: "",
    };

    const searchInput = document.getElementById("ap-filter-search");
    const clearBtn = document.getElementById("ap-search-clear");
    if (searchInput) searchInput.value = "";
    if (clearBtn) clearBtn.classList.add("d-none");

    [
        "ap-filter-status",
        "ap-filter-goal-status",
        "ap-filter-responsible",
        "ap-filter-category",
        "ap-filter-priority",
        "ap-filter-survey",
        "ap-filter-year",
    ].forEach((id) => {
        const el = document.getElementById(id);
        if (el) el.value = "";
    });

    fetchDashboardData();
}

// Alterna entre las vistas 'dashboard', 'wizard' y 'detail'
function switchView(viewName) {
    closeResponsiblePopover();
    state.activeView = viewName;
    const views = {
        dashboard: document.getElementById("view-dashboard"),
        wizard: document.getElementById("view-wizard"),
        detail: document.getElementById("view-detail"),
    };

    Object.entries(views).forEach(([key, el]) => {
        if (el) el.classList.toggle("d-none", key !== viewName);
    });
    window.scrollTo({ top: 0, behavior: "smooth" });
}

// Retorna la fecha actual en formato YYYY-MM-DD
function getTodayIso() {
    return new Date().toISOString().split("T")[0];
}

// Inicializa el Wizard en modo creación (alcance opcional, meta opcional)
function openWizardForCreate() {
    const opts = state.filterOptions;
    const defaultCategory = getOptionId(opts.categories[0]);
    const defaultSurvey = opts.surveys[0]?.id || "";
    const today = getTodayIso();

    state.wizard = {
        step: 1,
        isEdit: false,
        planId: "",
        ap_status: getOptionId((opts.statuses || [])[0]) || "Borrador",
        ap_name: "",
        ap_category: defaultCategory,
        ap_objective: "",
        ap_description: "",
        ap_priority:
            getOptionId(
                (opts.priorities || []).find((pr) => getOptionId(pr) === "Media") ||
                    (opts.priorities || [])[0]
            ) || "Media",
        ap_responsible: "",
        ap_start_date: today,
        ap_target_date: today,
        ap_origin_survey: defaultSurvey,
        ap_scope_type: "",
        ap_topic: "",
        ap_topic_label: "",
        ap_dimension: "",
        ap_dimension_label: "",
        ap_question: "",
        ap_question_label: "",
        ap_scope_label: "",
        has_valid_score: true,
        score_error_message: "",
        ap_goal_type: "",
        ap_qualitative_goal: "",
        ap_initial_score: 0,
        ap_target_score: 4.5,
        ap_scale_min: DEFAULT_SCALE_MIN,
        ap_scale_max: DEFAULT_SCALE_MAX,
        tasks: [
            {
                apt_title: "",
                apt_expected_result: "",
                apt_required_support: "",
                apt_responsible: "",
                apt_due_date: today,
                apt_status: getOptionId(opts.task_statuses[0]) || "Pendiente",
            },
        ],
        scopeCatalog: {
            topics: [],
            allTopics: [],
            dimensions: [],
            allDimensions: [],
            questions: [],
            allQuestions: [],
        },
    };

    const titleEl = document.getElementById("wizard-main-title");
    const crumbEl = document.getElementById("wizard-breadcrumb-current");
    const submitLbl = document.getElementById("btn-wizard-submit-label");
    if (titleEl) titleEl.textContent = "Nuevo Plan de Mejora";
    if (crumbEl) crumbEl.textContent = "Nuevo Plan";
    if (submitLbl) submitLbl.textContent = "Crear Plan";

    syncWizardInputsFromState();
    loadScopeCatalogForSurvey(defaultSurvey);
    setWizardStep(1);
    switchView("wizard");
}

// Inicializa el Wizard precargando un plan existente para edición
function openWizardForEdit(plan) {
    if (!plan) return;
    const defaultCategory = getOptionId(state.filterOptions.categories[0]);
    const resolvedCat = resolveCategoryValue(plan.ap_category) || defaultCategory;

    let inferredGoalType = plan.ap_goal_type || "";
    if (!inferredGoalType) {
        if (plan.ap_qualitative_goal) inferredGoalType = "Cualitativa";
        else if (Number(plan.ap_target_score || 0) > 0) inferredGoalType = "Cuantitativa";
    }

    state.wizard = {
        step: 1,
        isEdit: true,
        planId: plan.name,
        ap_status: plan.ap_status || "Borrador",
        ap_name: plan.ap_name || "",
        ap_category: resolvedCat,
        ap_objective: plan.ap_objective || "",
        ap_description: plan.ap_description || "",
        ap_priority: plan.ap_priority || "Media",
        ap_responsible: plan.ap_responsible || "",
        ap_start_date: plan.ap_start_date || getTodayIso(),
        ap_target_date: plan.ap_target_date || getTodayIso(),
        ap_origin_survey: plan.ap_origin_survey || "",
        ap_scope_type: plan.ap_scope_type || "",
        ap_topic: plan.ap_topic || "",
        ap_topic_label: plan.topic_label || "",
        ap_dimension: plan.ap_dimension || "",
        ap_dimension_label: plan.dimension_label || "",
        ap_question: plan.ap_question || "",
        ap_question_label: plan.question_label || "",
        ap_scope_label: plan.ap_scope_label || "",
        has_valid_score: true,
        score_error_message: "",
        ap_goal_type: inferredGoalType,
        ap_qualitative_goal: plan.ap_qualitative_goal || "",
        ap_initial_score: Number(plan.ap_initial_score ?? 0),
        ap_target_score: Number(plan.ap_target_score ?? 4.5),
        ap_scale_min: Number(plan.ap_scale_min ?? DEFAULT_SCALE_MIN),
        ap_scale_max: Number(plan.ap_scale_max ?? DEFAULT_SCALE_MAX),
        tasks:
            Array.isArray(plan.tasks) && plan.tasks.length > 0
                ? plan.tasks.map((t) => ({
                      apt_title: t.apt_title || "",
                      apt_expected_result: t.apt_expected_result || "",
                      apt_required_support: t.apt_required_support || "",
                      apt_responsible: t.apt_responsible || plan.ap_responsible || "",
                      apt_due_date: t.apt_due_date || plan.ap_target_date || getTodayIso(),
                      apt_status: t.apt_status || "Pendiente",
                  }))
                : [],
        scopeCatalog: {
            topics: [],
            allTopics: [],
            dimensions: [],
            allDimensions: [],
            questions: [],
            allQuestions: [],
        },
    };

    const titleEl = document.getElementById("wizard-main-title");
    const crumbEl = document.getElementById("wizard-breadcrumb-current");
    const submitLbl = document.getElementById("btn-wizard-submit-label");
    if (titleEl) titleEl.textContent = "Editar Plan de Mejora";
    if (crumbEl) crumbEl.textContent = plan.ap_name || "Editar Plan";
    if (submitLbl) submitLbl.textContent = "Guardar Cambios";

    syncWizardInputsFromState();
    loadScopeCatalogForSurvey(state.wizard.ap_origin_survey);
    setWizardStep(1);
    switchView("wizard");
}

// Sincroniza los campos del DOM con el estado actual del Wizard
function syncWizardInputsFromState() {
    const w = state.wizard;
    const setVal = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.value = val ?? "";
    };

    setVal("wiz-name", w.ap_name);
    setVal("wiz-category", w.ap_category);
    setVal("wiz-objective", w.ap_objective);
    setVal("wiz-description", w.ap_description);
    setVal("wiz-priority", w.ap_priority);
    updatePlanResponsibleTriggerUI(w.ap_responsible);
    setVal("wiz-start-date", w.ap_start_date);
    setVal("wiz-target-date", w.ap_target_date);
    setVal("wiz-survey", w.ap_origin_survey);
    setVal("wiz-scope-type", w.ap_scope_type);
    setVal("wiz-goal-type", w.ap_goal_type);
    setVal("wiz-qualitative-goal", w.ap_qualitative_goal);
    setVal("wiz-target-score", w.ap_target_score);

    updateScopeSelectorsVisibility();
    updateGoalTypeVisibility();
    renderWizardGoalPreview();
    renderWizardTasksTable();
}

// Muestra y habilita Tema (nivel superior), Dimensión (hija de Tema) y Pregunta según el tipo de alcance
function updateScopeSelectorsVisibility() {
    const w = state.wizard;
    const scopeType = w.ap_scope_type;
    const rowDimTopic = document.getElementById("wiz-scope-dim-topic-row");
    const grpTopic = document.getElementById("wiz-topic-group");
    const grpDim = document.getElementById("wiz-dimension-group");
    const grpQuestion = document.getElementById("wiz-question-group");
    const dimReqMark = document.getElementById("wiz-dimension-req");
    const topicSelect = document.getElementById("wiz-topic");
    const dimSelect = document.getElementById("wiz-dimension");
    const questionSelect = document.getElementById("wiz-question");

    const showTopic = ["Tema", "Dimensión", "Pregunta"].includes(scopeType);
    const showDim = ["Dimensión", "Pregunta"].includes(scopeType);
    const showQuestion = scopeType === "Pregunta";
    const hasTopic = Boolean(w.ap_topic);

    if (rowDimTopic) rowDimTopic.classList.toggle("d-none", !showTopic);
    if (grpTopic) grpTopic.classList.toggle("d-none", !showTopic);
    if (grpDim) grpDim.classList.toggle("d-none", !showDim);
    if (grpQuestion) grpQuestion.classList.toggle("d-none", !showQuestion);

    if (dimReqMark) {
        dimReqMark.classList.toggle("d-none", scopeType !== "Dimensión");
    }

    if (topicSelect) topicSelect.disabled = !showTopic;
    if (dimSelect) dimSelect.disabled = !showDim || !hasTopic;
    if (questionSelect) questionSelect.disabled = !showQuestion || !hasTopic;
}

// Sincroniza la tarjeta activa y muestra el bloque correspondiente (Cuantitativa, Cualitativa o Sin meta)
function updateGoalTypeVisibility() {
    const goalType = state.wizard.ap_goal_type || "";
    const hiddenInput = document.getElementById("wiz-goal-type");
    if (hiddenInput) hiddenInput.value = goalType;

    document.querySelectorAll("#wiz-goal-type-cards .ap-goal-type-card").forEach((card) => {
        const isSelected = (card.dataset.goalType || "") === goalType;
        card.classList.toggle("active", isSelected);
        card.setAttribute("aria-checked", isSelected ? "true" : "false");
    });

    document.getElementById("wiz-goal-quant-section")?.classList.toggle("d-none", goalType !== "Cuantitativa");
    document.getElementById("wiz-goal-qual-section")?.classList.toggle("d-none", goalType !== "Cualitativa");
    document.getElementById("wiz-goal-none-banner")?.classList.toggle("d-none", goalType !== "");
}

// Filtra las dimensiones mostradas en #wiz-dimension estrictamente según el Tema seleccionado
function filterAndRenderDimensionsSelect() {
    const w = state.wizard;
    const allDimensions = w.scopeCatalog.allDimensions || [];
    const dimEl = document.getElementById("wiz-dimension");

    if (!w.ap_topic) {
        w.scopeCatalog.dimensions = [];
        w.ap_dimension = "";
        w.ap_dimension_label = "";
        populateSelect("wiz-dimension", [], "Selecciona primero un tema...", false);
        if (dimEl) {
            dimEl.value = "";
            dimEl.disabled = true;
        }
        return;
    }

    const filteredDims = allDimensions.filter(
        (d) => Array.isArray(d.topics) && d.topics.includes(w.ap_topic)
    );
    w.scopeCatalog.dimensions = filteredDims;

    let dimPlaceholder = "Seleccionar dimensión...";
    if (w.ap_scope_type === "Pregunta") {
        dimPlaceholder =
            filteredDims.length > 0
                ? "Todas las dimensiones..."
                : "Sin dimensiones para este tema";
    } else if (filteredDims.length === 0) {
        dimPlaceholder = "Sin dimensiones para este tema";
    }

    populateSelect("wiz-dimension", filteredDims, dimPlaceholder, false);

    if (dimEl) {
        dimEl.disabled = !["Dimensión", "Pregunta"].includes(w.ap_scope_type);
        if (w.ap_dimension && filteredDims.some((d) => d.id === w.ap_dimension)) {
            dimEl.value = w.ap_dimension;
            w.ap_dimension_label = findLabelById(allDimensions, w.ap_dimension);
        } else {
            w.ap_dimension = "";
            w.ap_dimension_label = "";
            dimEl.value = "";
        }
    }
}

// Filtra las preguntas mostradas en #wiz-question según el Tema y la Dimensión seleccionados
function filterAndRenderQuestionsSelect() {
    const w = state.wizard;
    const baseQuestions = w.scopeCatalog.allQuestions || [];
    const questionEl = document.getElementById("wiz-question");

    if (!w.ap_topic) {
        w.scopeCatalog.questions = [];
        w.ap_question = "";
        w.ap_question_label = "";
        populateSelect("wiz-question", [], "Selecciona primero un tema...", false);
        if (questionEl) {
            questionEl.value = "";
            questionEl.disabled = true;
        }
        return;
    }

    const filtered = baseQuestions.filter((q) => {
        const matchTopic = !w.ap_topic || q.topic === w.ap_topic;
        const matchDim = !w.ap_dimension || q.dimension === w.ap_dimension;
        return matchTopic && matchDim;
    });
    w.scopeCatalog.questions = filtered;

    const placeholder =
        filtered.length > 0 ? "Selecciona pregunta" : "Sin preguntas para este filtro";
    populateSelect("wiz-question", filtered, placeholder, false);

    if (questionEl) {
        questionEl.disabled = w.ap_scope_type !== "Pregunta";
        if (w.ap_question && filtered.some((q) => q.id === w.ap_question)) {
            questionEl.value = w.ap_question;
            const qMatch = filtered.find((q) => q.id === w.ap_question);
            if (qMatch) {
                w.ap_question_label = qMatch.label || w.ap_question;
                if (!w.ap_dimension && qMatch.dimension) {
                    w.ap_dimension = qMatch.dimension;
                    w.ap_dimension_label =
                        qMatch.dimension_label ||
                        findLabelById(w.scopeCatalog.allDimensions || [], qMatch.dimension);
                }
            }
        } else {
            w.ap_question = "";
            w.ap_question_label = "";
            questionEl.value = "";
        }
    }
}

// Carga desde backend los temas (nivel superior), dimensiones y preguntas de las mediciones del cliente
async function loadScopeCatalogForSurvey(surveyName) {
    const w = state.wizard;
    const requestId = ++scopeRequestSeq;

    try {
        const res = await callBackend(
            "get_survey_scope_options",
            {
                survey_name: surveyName || "",
                scope_type: w.ap_scope_type,
                topic: w.ap_topic,
                dimension: w.ap_dimension,
            },
            "GET"
        );

        if (requestId !== scopeRequestSeq) return;

        if (res) {
            const allTopics = res.all_topics || res.topics || [];
            const allDimensions = res.all_dimensions || res.dimensions || [];
            const allQuestions = res.all_questions || res.questions || [];
            w.scopeCatalog = {
                topics: allTopics,
                allTopics,
                dimensions: res.dimensions || allDimensions,
                allDimensions,
                questions: res.questions || allQuestions,
                allQuestions,
            };

            const topicPlaceholder =
                allTopics.length > 0 ? "Seleccionar tema..." : "Sin temas en esta medición";
            populateSelect("wiz-topic", allTopics, topicPlaceholder, false);

            const topicEl = document.getElementById("wiz-topic");
            if (topicEl) {
                if (w.ap_topic && allTopics.some((t) => t.id === w.ap_topic)) {
                    topicEl.value = w.ap_topic;
                    w.ap_topic_label = findLabelById(allTopics, w.ap_topic);
                } else {
                    w.ap_topic = "";
                    w.ap_topic_label = "";
                    topicEl.value = "";
                }
            }

            filterAndRenderDimensionsSelect();
            filterAndRenderQuestionsSelect();
            updateScopeSelectorsVisibility();
        }
        if (surveyName) {
            await refreshWizardInitialScore();
        }
    } catch (err) {
        if (requestId !== scopeRequestSeq) return;
        console.error("[iq_action_plan] Error cargando alcance:", err);
        w.scopeCatalog = {
            topics: [],
            allTopics: [],
            dimensions: [],
            allDimensions: [],
            questions: [],
            allQuestions: [],
        };
        populateSelect("wiz-topic", [], "Seleccionar tema...", false);
        populateSelect("wiz-dimension", [], "Selecciona primero un tema...", false);
        populateSelect("wiz-question", [], "Selecciona primero un tema...", false);
        updateScopeSelectorsVisibility();
        showNotification("No fue posible cargar los temas y dimensiones de la medición.", "error");
    }
}

// Consulta el puntaje inicial oficial para el alcance seleccionado
async function refreshWizardInitialScore() {
    const w = state.wizard;
    if (!w.ap_origin_survey) return;
    try {
        const res = await callBackend(
            "get_scope_initial_score",
            {
                survey_name: w.ap_origin_survey,
                scope_type: w.ap_scope_type || "Medición",
                topic: w.ap_topic,
                dimension: w.ap_dimension,
                question: w.ap_question,
            },
            "GET"
        );
        if (res) {
            w.has_valid_score = res.has_score !== false && res.initial_score !== null;
            w.score_error_message = res.message || "";
            w.ap_initial_score = Number(res.initial_score ?? 0);
            w.ap_scale_min = Number(res.scale_min ?? DEFAULT_SCALE_MIN);
            w.ap_scale_max = Number(res.scale_max ?? DEFAULT_SCALE_MAX);
            w.ap_scope_label = res.scope_label || "";

            const outOfBounds =
                Number.isNaN(w.ap_target_score) ||
                w.ap_target_score < w.ap_scale_min ||
                w.ap_target_score > w.ap_scale_max;
            if (w.has_valid_score && (!w.isEdit || outOfBounds)) {
                const suggested = Math.min(
                    w.ap_scale_max,
                    Number((w.ap_initial_score + 0.5).toFixed(2))
                );
                w.ap_target_score = Math.max(w.ap_scale_min, suggested);
            }

            if (res.topic_label) {
                w.ap_topic_label = res.topic_label;
            }
            if (res.dimension && !w.ap_dimension && w.ap_scope_type === "Pregunta") {
                w.ap_dimension = res.dimension;
            }
            if (res.dimension_label) {
                w.ap_dimension_label = res.dimension_label;
            }
            if (res.question_label) {
                w.ap_question_label = res.question_label;
            }
            renderWizardGoalPreview();
        }
    } catch (err) {
        w.has_valid_score = false;
        w.score_error_message = NO_SCORE_MESSAGE;
        console.error("[iq_action_plan] Error calculando puntaje inicial:", err);
    }
}

// Actualiza las tarjetas y barra de progreso del Paso 3 (incluyendo incremento en %)
function renderWizardGoalPreview() {
    const w = state.wizard;
    const initial = Number(w.ap_initial_score || 0);
    const target = Number(w.ap_target_score || 0);
    const inc = formatIncrementWithPct(initial, target);
    const scaleMin = Number(w.ap_scale_min ?? DEFAULT_SCALE_MIN);
    const scaleMax = Number(w.ap_scale_max ?? DEFAULT_SCALE_MAX);
    const scaleMid = Number(((scaleMin + scaleMax) / 2).toFixed(2));

    const initEl = document.getElementById("wiz-initial-score-display");
    const incEl = document.getElementById("wiz-increment-display");
    const scopeCapEl = document.getElementById("wiz-scope-caption");
    const scaleCapEl = document.getElementById("wiz-scale-caption");
    const rangeTextEl = document.getElementById("wiz-goal-range-text");
    const barFillEl = document.getElementById("wiz-goal-bar-fill");
    const targetInput = document.getElementById("wiz-target-score");
    const noScoreWarn = document.getElementById("wiz-quant-noscore-warn");

    if (noScoreWarn) {
        noScoreWarn.classList.toggle("d-none", w.has_valid_score);
    }

    if (targetInput) {
        targetInput.min = String(scaleMin);
        targetInput.max = String(scaleMax);
        targetInput.placeholder = formatScoreValue(scaleMax);
        if (document.activeElement !== targetInput) {
            targetInput.value = target;
        }
    }

    if (initEl) initEl.textContent = formatScoreValue(initial);
    if (incEl) {
        incEl.innerHTML = `${escapeHtml(inc.diffStr)} <span class="ap-goal-pct-badge">(${escapeHtml(inc.pctStr)})</span>`;
        incEl.classList.toggle("ap-goal-big-num--green", inc.diff >= 0);
    }
    if (scopeCapEl) {
        scopeCapEl.textContent = w.ap_scope_label || "Resultado de la medición seleccionada";
    }
    if (scaleCapEl) {
        scaleCapEl.textContent = `Puntaje objetivo (${scaleMin}-${scaleMax})`;
    }
    if (rangeTextEl) {
        rangeTextEl.innerHTML = `${formatScoreValue(initial)} &rarr; ${formatScoreValue(target)}`;
    }

    const span = scaleMax - scaleMin > 0 ? scaleMax - scaleMin : DEFAULT_SCALE_MAX - DEFAULT_SCALE_MIN;
    const pct = Math.max(0, Math.min(100, ((target - scaleMin) / span) * 100));
    if (barFillEl) barFillEl.style.width = `${pct}%`;

    const minLbl = document.getElementById("wiz-scale-min-label");
    const midLbl = document.getElementById("wiz-scale-mid-label");
    const maxLbl = document.getElementById("wiz-scale-max-label");
    if (minLbl) minLbl.textContent = scaleMin;
    if (midLbl) midLbl.textContent = scaleMid;
    if (maxLbl) maxLbl.textContent = scaleMax;
}

// Renderiza la tabla editable de acciones del Paso 4 con selector desplegable de responsable
function renderWizardTasksTable() {
    const tbody = document.getElementById("wiz-tasks-tbody");
    if (!tbody) return;

    const responsibles = state.filterOptions.responsibles || [];
    const statuses = state.filterOptions.task_statuses || [];

    tbody.innerHTML = state.wizard.tasks
        .map((task, idx) => {
            const hasResp = Boolean(task.apt_responsible);
            const respLabel = hasResp
                ? findLabelById(responsibles, task.apt_responsible)
                : "Asignar responsable";

            const statusOptions = statuses
                .map(
                    (st) =>
                        `<option value="${escapeHtml(st)}" ${
                            st === task.apt_status ? "selected" : ""
                        }>${escapeHtml(st)}</option>`
                )
                .join("");

            return `
                <tr data-task-index="${idx}">
                    <td>
                        <input
                            type="text"
                            class="ap-input-box ap-task-input-title"
                            data-idx="${idx}"
                            placeholder="Nombre de la acción"
                            value="${escapeHtml(task.apt_title)}">
                    </td>
                    <td>
                        <input
                            type="text"
                            class="ap-input-box ap-task-input-result"
                            data-idx="${idx}"
                            placeholder="Ej. 90% de asistencia"
                            value="${escapeHtml(task.apt_expected_result || "")}">
                    </td>
                    <td>
                        <input
                            type="text"
                            class="ap-input-box ap-task-input-support"
                            data-idx="${idx}"
                            placeholder="Ej. Presupuesto / RRHH"
                            value="${escapeHtml(task.apt_required_support || "")}">
                    </td>
                    <td>
                        <div class="ap-combobox" data-idx="${idx}">
                            <button
                                type="button"
                                class="ap-combobox-trigger ap-task-resp-trigger"
                                data-idx="${idx}"
                                aria-haspopup="listbox"
                                aria-expanded="false">
                                <span class="ap-combobox-trigger-text ${hasResp ? "" : "is-placeholder"}">${escapeHtml(respLabel)}</span>
                                <i class="fa fa-angle-down ap-combobox-chevron" aria-hidden="true"></i>
                            </button>
                        </div>
                    </td>
                    <td>
                        <input
                            type="date"
                            class="ap-input-box ap-task-input-date"
                            data-idx="${idx}"
                            value="${escapeHtml(task.apt_due_date)}">
                    </td>
                    <td>
                        <select class="ap-select-box ap-task-select-status" data-idx="${idx}">
                            ${statusOptions}
                        </select>
                    </td>
                    <td class="text-center">
                        <button
                            type="button"
                            class="ap-btn-icon-trash"
                            data-remove-idx="${idx}"
                            title="Eliminar acción"
                            aria-label="Eliminar acción">
                            <i class="fa fa-trash-o" aria-hidden="true"></i>
                        </button>
                    </td>
                </tr>
            `;
        })
        .join("");
}

// Resuelve el dt_title del Tema seleccionado para el Paso 5 (Resumen)
function resolveSummaryTopicLabel(w) {
    if (!w.ap_topic) return "-";
    const fromAllTopics = findLabelById(w.scopeCatalog.allTopics || [], w.ap_topic);
    if (fromAllTopics && fromAllTopics !== "-" && fromAllTopics !== w.ap_topic) {
        return fromAllTopics;
    }
    const allQuestions = w.scopeCatalog.allQuestions || w.scopeCatalog.questions || [];
    const qWithTopic = allQuestions.find((q) => q.topic === w.ap_topic && q.topic_label);
    if (qWithTopic && qWithTopic.topic_label) {
        return qWithTopic.topic_label;
    }
    if (w.ap_topic_label && w.ap_topic_label !== w.ap_topic) {
        return w.ap_topic_label;
    }
    return fromAllTopics || w.ap_topic;
}

// Resuelve el dt_title de la Dimensión seleccionada o inferida para el Paso 5 (Resumen)
function resolveSummaryDimensionLabel(w) {
    const allQuestions = w.scopeCatalog.allQuestions || w.scopeCatalog.questions || [];
    const selectedQuestion = allQuestions.find((q) => q.id === w.ap_question) || null;
    const dimId =
        w.ap_dimension ||
        (w.ap_scope_type === "Pregunta" && selectedQuestion ? selectedQuestion.dimension : "");

    if (!dimId) {
        return "No aplica / Sin dimensión";
    }

    const fromAllDims = findLabelById(w.scopeCatalog.allDimensions || [], dimId);
    if (fromAllDims && fromAllDims !== "-" && fromAllDims !== dimId) {
        return fromAllDims;
    }

    const fromDims = findLabelById(w.scopeCatalog.dimensions || [], dimId);
    if (fromDims && fromDims !== "-" && fromDims !== dimId) {
        return fromDims;
    }

    if (selectedQuestion && selectedQuestion.dimension === dimId && selectedQuestion.dimension_label) {
        return selectedQuestion.dimension_label;
    }

    const anyQuestionWithDim = allQuestions.find((q) => q.dimension === dimId && q.dimension_label);
    if (anyQuestionWithDim && anyQuestionWithDim.dimension_label) {
        return anyQuestionWithDim.dimension_label;
    }

    if (w.ap_dimension_label && w.ap_dimension_label !== dimId) {
        return w.ap_dimension_label;
    }

    return fromAllDims || fromDims || dimId;
}

// Resuelve el qn_statement de la Pregunta seleccionada para el Paso 5 (Resumen)
function resolveSummaryQuestionLabel(w) {
    if (!w.ap_question) return "-";
    const allQuestions = w.scopeCatalog.allQuestions || w.scopeCatalog.questions || [];
    const fromAll = findLabelById(allQuestions, w.ap_question);
    if (fromAll && fromAll !== "-" && fromAll !== w.ap_question) {
        return fromAll;
    }
    if (w.ap_question_label && w.ap_question_label !== w.ap_question) {
        return w.ap_question_label;
    }
    return fromAll || w.ap_question;
}

// Rellena las 4 tarjetas de resumen en el Paso 5
function renderWizardSummary() {
    const w = state.wizard;
    const opts = state.filterOptions;

    const setTxt = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.textContent = val || "-";
    };

    setTxt("sum-name", w.ap_name);
    setTxt("sum-objective", w.ap_objective);
    setTxt("sum-description", w.ap_description || "-");
    setTxt("sum-category", findLabelById(opts.categories, w.ap_category));
    setTxt("sum-priority", w.ap_priority);
    setTxt("sum-responsible", findLabelById(opts.responsibles, w.ap_responsible));
    setTxt("sum-dates", `${w.ap_start_date || "-"} → ${w.ap_target_date || "-"}`);

    setTxt("sum-survey", findLabelById(opts.surveys, w.ap_origin_survey));
    setTxt("sum-scope-type", w.ap_scope_type || "Sin especificar (opcional)");
    setTxt("sum-topic", resolveSummaryTopicLabel(w));
    setTxt("sum-dimension", resolveSummaryDimensionLabel(w));
    setTxt("sum-question", resolveSummaryQuestionLabel(w));

    const showTopic = ["Tema", "Dimensión", "Pregunta"].includes(w.ap_scope_type);
    const showDim = ["Dimensión", "Pregunta"].includes(w.ap_scope_type);
    const showQuestion = w.ap_scope_type === "Pregunta";

    document.getElementById("sum-row-topic")?.classList.toggle("d-none", !showTopic);
    document.getElementById("sum-row-dimension")?.classList.toggle("d-none", !showDim);
    document.getElementById("sum-row-question")?.classList.toggle("d-none", !showQuestion);

    // Resumen de Meta (Cuantitativa, Cualitativa o Sin meta)
    const quantWrap = document.getElementById("sum-goal-quant-wrap");
    const qualWrap = document.getElementById("sum-goal-qual-wrap");
    const noneWrap = document.getElementById("sum-goal-none-wrap");

    quantWrap?.classList.toggle("d-none", w.ap_goal_type !== "Cuantitativa");
    qualWrap?.classList.toggle("d-none", w.ap_goal_type !== "Cualitativa");
    noneWrap?.classList.toggle("d-none", Boolean(w.ap_goal_type));

    if (w.ap_goal_type === "Cuantitativa") {
        const inc = formatIncrementWithPct(w.ap_initial_score, w.ap_target_score);
        setTxt("sum-initial-score", formatScoreValue(w.ap_initial_score));
        setTxt("sum-target-score", formatScoreValue(w.ap_target_score));
        setTxt("sum-increment-score", inc.combined);
    } else if (w.ap_goal_type === "Cualitativa") {
        setTxt("sum-qualitative-goal", w.ap_qualitative_goal || "-");
    }

    const tasksHeading = document.getElementById("sum-tasks-heading");
    const tasksListEl = document.getElementById("sum-tasks-list");
    const validTasks = w.tasks.filter((t) => (t.apt_title || "").trim() !== "");

    if (tasksHeading) {
        tasksHeading.textContent = `ACCIONES (${validTasks.length})`;
    }

    if (tasksListEl) {
        if (validTasks.length === 0) {
            tasksListEl.innerHTML = `<p class="text-muted small mb-0">Sin acciones registradas.</p>`;
        } else {
            tasksListEl.innerHTML = validTasks
                .map((t) => {
                    const title = escapeHtml((t.apt_title || "").trim());
                    const resp = escapeHtml(findLabelById(opts.responsibles, t.apt_responsible));
                    const due = escapeHtml(t.apt_due_date || "Sin fecha");
                    const st = escapeHtml(t.apt_status || "Pendiente");
                    const resTxt = (t.apt_expected_result || "").trim();
                    const supTxt = (t.apt_required_support || "").trim();
                    const extras = [];
                    if (resTxt) extras.push(`Indicador: ${escapeHtml(resTxt)}`);
                    if (supTxt) extras.push(`Apoyo: ${escapeHtml(supTxt)}`);
                    return `
                        <div class="ap-summary-task-item">
                            <div>
                                <div class="ap-summary-task-name">${title}</div>
                                <div class="ap-summary-task-meta">${resp} · ${due}</div>
                                ${extras.length > 0 ? `<div class="ap-summary-task-meta">${extras.join(" · ")}</div>` : ""}
                            </div>
                            <span class="ap-pill-goal ap-pill-goal--pending">${st}</span>
                        </div>
                    `;
                })
                .join("");
        }
    }
}

// Guarda en state.wizard los valores de los inputs del paso actual
function captureCurrentStepInputs() {
    const w = state.wizard;
    const getVal = (id) => (document.getElementById(id)?.value || "").trim();

    if (w.step === 1) {
        w.ap_name = getVal("wiz-name");
        w.ap_category = getVal("wiz-category");
        w.ap_objective = getVal("wiz-objective");
        w.ap_description = getVal("wiz-description");
        w.ap_priority = getVal("wiz-priority");
        w.ap_responsible = getVal("wiz-responsible");
        w.ap_start_date = getVal("wiz-start-date");
        w.ap_target_date = getVal("wiz-target-date");
    } else if (w.step === 2) {
        w.ap_origin_survey = getVal("wiz-survey");
        w.ap_scope_type = getVal("wiz-scope-type");
        w.ap_topic = getVal("wiz-topic");
        w.ap_dimension = getVal("wiz-dimension");
        w.ap_question = getVal("wiz-question");

        if (w.ap_topic) {
            w.ap_topic_label = resolveSummaryTopicLabel(w);
        }
        if (w.ap_dimension) {
            w.ap_dimension_label = resolveSummaryDimensionLabel(w);
        }

        if (w.ap_scope_type === "Pregunta" && w.ap_question) {
            const allQuestions = w.scopeCatalog.allQuestions || w.scopeCatalog.questions || [];
            const qObj = allQuestions.find((q) => q.id === w.ap_question);
            if (qObj) {
                w.ap_question_label = qObj.label || w.ap_question;
                if (!w.ap_topic && qObj.topic) {
                    w.ap_topic = qObj.topic;
                    w.ap_topic_label =
                        qObj.topic_label ||
                        findLabelById(w.scopeCatalog.allTopics || [], qObj.topic);
                }
                if (!w.ap_dimension && qObj.dimension) {
                    w.ap_dimension = qObj.dimension;
                    w.ap_dimension_label =
                        qObj.dimension_label ||
                        findLabelById(w.scopeCatalog.allDimensions || [], qObj.dimension);
                }
            }
        }
    } else if (w.step === 3) {
        w.ap_goal_type = getVal("wiz-goal-type");
        w.ap_qualitative_goal = getVal("wiz-qualitative-goal");
        w.ap_target_score = Number(document.getElementById("wiz-target-score")?.value || 0);
    }
}

// Valida los campos obligatorios de cada paso del Wizard
function validateWizardStep(step) {
    captureCurrentStepInputs();
    const w = state.wizard;

    if (step === 1) {
        if (!w.ap_name) {
            showNotification("Ingresa el nombre del plan.", "error");
            return false;
        }
        if (!w.ap_category) {
            showNotification("Selecciona una categoría para el plan.", "error");
            return false;
        }
        if (!w.ap_objective) {
            showNotification("Ingresa el objetivo del plan.", "error");
            return false;
        }
        if (!w.ap_responsible) {
            showNotification("Selecciona un responsable válido del listado.", "error");
            return false;
        }
        if (!w.ap_start_date || !w.ap_target_date) {
            showNotification("Ingresa las fechas de inicio y objetivo.", "error");
            return false;
        }
    } else if (step === 2) {
        if (!w.ap_origin_survey) {
            showNotification("Selecciona la medición de origen.", "error");
            return false;
        }
        if (["Tema", "Dimensión", "Pregunta"].includes(w.ap_scope_type) && !w.ap_topic) {
            showNotification("Selecciona un tema.", "error");
            return false;
        }
        if (w.ap_scope_type === "Dimensión" && !w.ap_dimension) {
            showNotification("Selecciona una dimensión.", "error");
            return false;
        }
        if (w.ap_scope_type === "Pregunta" && !w.ap_question) {
            showNotification("Selecciona una pregunta.", "error");
            return false;
        }
    } else if (step === 3) {
        if (w.ap_goal_type === "Cuantitativa") {
            if (!w.has_valid_score) {
                showNotification(w.score_error_message || NO_SCORE_MESSAGE, "error");
                return false;
            }
            const min = Number(w.ap_scale_min ?? DEFAULT_SCALE_MIN);
            const max = Number(w.ap_scale_max ?? DEFAULT_SCALE_MAX);
            if (Number.isNaN(w.ap_target_score) || w.ap_target_score < min || w.ap_target_score > max) {
                showNotification(`El puntaje objetivo debe estar entre ${min} y ${max}.`, "error");
                return false;
            }
        } else if (w.ap_goal_type === "Cualitativa") {
            if (!w.ap_qualitative_goal) {
                showNotification("Describe la meta cualitativa o elige 'Sin meta'.", "error");
                return false;
            }
        }
    } else if (step === 4) {
        for (let i = 0; i < w.tasks.length; i += 1) {
            const t = w.tasks[i];
            const title = (t.apt_title || "").trim();
            const resp = (t.apt_responsible || "").trim();
            const due = (t.apt_due_date || "").trim();
            const st = (t.apt_status || "").trim();

            if (!title || !resp || !due || !st) {
                showNotification(
                    `Completa nombre, responsable, fecha compromiso y estado en la acción #${i + 1} (o elimina la fila si no la necesitas).`,
                    "error"
                );
                return false;
            }

            if (w.ap_start_date && due < w.ap_start_date) {
                const proceed = window.confirm(
                    `Advertencia: La fecha compromiso de la acción "${title}" (${due}) es anterior a la fecha de inicio del plan (${w.ap_start_date}). ¿Deseas continuar de todos modos?`
                );
                if (!proceed) return false;
            }
        }
    }
    return true;
}

// Activa un paso del Wizard actualizando los nodos del stepper y botones inferiores
function setWizardStep(stepNumber) {
    closeResponsiblePopover();
    state.wizard.step = stepNumber;

    document.querySelectorAll(".ap-step-node").forEach((node) => {
        const s = Number(node.dataset.stepIndicator);
        const circle = node.querySelector(".ap-step-circle");
        node.classList.remove("active", "completed");

        if (s < stepNumber) {
            node.classList.add("completed");
            if (circle) circle.innerHTML = `<i class="fa fa-check" aria-hidden="true"></i>`;
        } else if (s === stepNumber) {
            node.classList.add("active");
            if (circle) circle.innerHTML = `<span class="ap-step-num">${s}</span>`;
        } else {
            if (circle) circle.innerHTML = `<span class="ap-step-num">${s}</span>`;
        }
    });

    document.querySelectorAll(".ap-wizard-pane").forEach((pane) => {
        const p = Number(pane.dataset.stepPane);
        pane.classList.toggle("d-none", p !== stepNumber);
    });

    if (stepNumber === 3) {
        updateGoalTypeVisibility();
        renderWizardGoalPreview();
    } else if (stepNumber === 4) {
        renderWizardTasksTable();
    } else if (stepNumber === 5) {
        renderWizardSummary();
    }

    const prevBtn = document.getElementById("btn-wizard-prev");
    const nextBtn = document.getElementById("btn-wizard-next");
    const submitBtn = document.getElementById("btn-wizard-submit");

    if (prevBtn) prevBtn.disabled = stepNumber === 1;
    if (nextBtn) nextBtn.classList.toggle("d-none", stepNumber === 5);
    if (submitBtn) submitBtn.classList.toggle("d-none", stepNumber !== 5);
}

// Envía el formulario completo del Wizard al backend
async function submitWizardPlan() {
    captureCurrentStepInputs();
    const w = state.wizard;

    const validTasks = w.tasks.filter((t) => (t.apt_title || "").trim() !== "");
    const payload = {
        name: w.isEdit ? w.planId : "",
        ap_name: w.ap_name,
        ap_category: resolveCategoryValue(w.ap_category),
        ap_priority: w.ap_priority,
        ap_responsible: w.ap_responsible,
        ap_start_date: w.ap_start_date,
        ap_target_date: w.ap_target_date,
        ap_objective: w.ap_objective,
        ap_description: w.ap_description,
        ap_origin_survey: w.ap_origin_survey,
        ap_scope_type: w.ap_scope_type,
        ap_topic: w.ap_topic,
        ap_dimension: w.ap_dimension,
        ap_question: w.ap_question,
        ap_scope_label: w.ap_scope_label,
        ap_goal_type: w.ap_goal_type,
        ap_qualitative_goal: w.ap_qualitative_goal,
        ap_initial_score: w.ap_initial_score,
        ap_target_score: w.ap_goal_type === "Cuantitativa" ? w.ap_target_score : 0,
        ap_scale_min: w.ap_scale_min,
        ap_scale_max: w.ap_scale_max,
        ap_status: w.isEdit ? w.ap_status || "Borrador" : "Borrador",
        tasks: validTasks,
    };

    try {
        const res = await callBackend("save_action_plan", { payload }, "POST");
        if (res && res.dashboard) {
            state.kpis = { ...state.kpis, ...res.dashboard.kpis };
            state.items = res.dashboard.items || [];
            renderKpis();
            renderPlansTable();
        } else {
            await fetchDashboardData();
        }
        showNotification(
            w.isEdit ? "Plan actualizado correctamente." : "Plan de mejora creado en estado Borrador.",
            "success"
        );
        switchView("dashboard");
    } catch (err) {
        console.error("[iq_action_plan] Error al guardar el plan:", err);
        showNotification("Error al guardar el plan. Verifica los campos obligatorios.", "error");
    }
}

// Consulta y abre la vista de detalle de un plan específico
async function openPlanDetail(planName) {
    if (!planName) return;
    try {
        const res = await callBackend("get_action_plan_detail", { name: planName }, "GET");
        if (res && res.plan) {
            state.currentDetail = res;
            state.openNoteTaskNames.clear();
            renderPlanDetailView(res.plan, res.compatible_surveys || []);
            switchView("detail");
        }
    } catch (err) {
        console.error("[iq_action_plan] Error abriendo detalle:", err);
        showNotification("No fue posible cargar el detalle del plan.", "error");
    }
}

// Renderiza los datos, tareas (con indicador, apoyo y notas/comentarios) y métricas en Detalle
function renderPlanDetailView(plan, compatibleSurveys) {
    const setTxt = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.textContent = val ?? "-";
    };

    setTxt("detail-breadcrumb-current", plan.ap_name || plan.name);
    setTxt("det-plan-name", plan.ap_name || plan.name);
    setTxt(
        "det-plan-subtitle",
        `${plan.origin_survey_name || "-"} · Responsable: ${plan.responsible_name || "-"}`
    );

    const statusBadge = document.getElementById("det-status-badge");
    if (statusBadge) {
        statusBadge.className = `ap-pill-status ${getStatusPillClass(plan.ap_status)}`;
        statusBadge.innerHTML = `<span class="ap-status-dot"></span>${escapeHtml(plan.ap_status)}`;
    }

    const prioBadge = document.getElementById("det-priority-badge");
    if (prioBadge) {
        prioBadge.className = `ap-pill-priority ${getPriorityPillClass(plan.ap_priority)}`;
        prioBadge.textContent = `Prioridad ${plan.ap_priority}`;
    }

    const catBadge = document.getElementById("det-category-badge");
    if (catBadge) {
        catBadge.className = "ap-pill-category";
        catBadge.textContent =
            plan.category_name ||
            findLabelById(state.filterOptions.categories, plan.ap_category) ||
            plan.ap_category ||
            "-";
    }

    const statusSelect = document.getElementById("det-change-status");
    if (statusSelect) statusSelect.value = plan.ap_status;

    setTxt("det-objective", plan.ap_objective);
    setTxt("det-description", plan.ap_description || "-");
    setTxt("det-survey", plan.origin_survey_name);
    setTxt(
        "det-scope",
        plan.ap_scope_type
            ? `${plan.ap_scope_type}: ${plan.ap_scope_label || "-"}`
            : plan.ap_scope_label || "General"
    );
    setTxt("det-responsible", plan.responsible_name);
    setTxt("det-dates", `${plan.ap_start_date_formatted} → ${plan.ap_target_date_formatted}`);

    const goalBadge = document.getElementById("det-goal-badge");
    if (goalBadge) {
        goalBadge.className = `ap-pill-goal ${getGoalPillClass(plan.ap_goal_status)}`;
        goalBadge.textContent = plan.ap_goal_status;
    }

    // Mostrar bloque según tipo de meta (Cuantitativa, Cualitativa o Sin meta)
    const goalType = plan.ap_goal_type || (Number(plan.ap_target_score || 0) > 0 ? "Cuantitativa" : "");
    document.getElementById("det-goal-quant-block")?.classList.toggle("d-none", goalType !== "Cuantitativa");
    document.getElementById("det-goal-qual-block")?.classList.toggle("d-none", goalType !== "Cualitativa");
    document.getElementById("det-goal-none-block")?.classList.toggle("d-none", Boolean(goalType));

    if (goalType === "Cualitativa") {
        setTxt("det-qualitative-goal-text", plan.ap_qualitative_goal || "-");
    } else if (goalType === "Cuantitativa") {
        const expInc = formatIncrementWithPct(plan.ap_initial_score, plan.ap_target_score);
        setTxt("det-initial-score", formatScoreValue(plan.ap_initial_score));
        setTxt("det-target-score", `${formatScoreValue(plan.ap_target_score)} (${expInc.pctStr})`);
        setTxt(
            "det-posterior-score",
            plan.ap_posterior_score !== null && plan.ap_posterior_score !== undefined
                ? formatScoreValue(plan.ap_posterior_score)
                : "-"
        );

        const varScore = plan.ap_observed_variation;
        setTxt(
            "det-variation-score",
            varScore !== null && varScore !== undefined
                ? varScore >= 0
                    ? `+${Number(varScore).toFixed(2)}`
                    : `${Number(varScore).toFixed(2)}`
                : "-"
        );

        const diffScore = plan.ap_goal_difference;
        setTxt(
            "det-goal-diff-score",
            diffScore !== null && diffScore !== undefined
                ? diffScore >= 0
                    ? `+${Number(diffScore).toFixed(2)}`
                    : `${Number(diffScore).toFixed(2)}`
                : "-"
        );

        const rawAchPct = plan.ap_goal_achievement_pct;
        const visualAchPct =
            rawAchPct !== null && rawAchPct !== undefined
                ? Math.max(0, Math.min(100, Math.round(Number(rawAchPct))))
                : 0;
        setTxt(
            "det-goal-achievement-pct",
            rawAchPct !== null && rawAchPct !== undefined
                ? `${Number(rawAchPct).toFixed(1)}%`
                : "Sin evaluar"
        );
        const achBar = document.getElementById("det-goal-achievement-bar");
        if (achBar) achBar.style.width = `${visualAchPct}%`;

        const hasCompatible = Array.isArray(compatibleSurveys) && compatibleSurveys.length > 0;
        populateSelect(
            "det-comparison-survey",
            compatibleSurveys,
            hasCompatible
                ? "Seleccionar medición compatible..."
                : "Sin mediciones compatibles disponibles"
        );
        const compSelect = document.getElementById("det-comparison-survey");
        const evalBtn = document.getElementById("btn-evaluate-impact");
        const noCompatibleMsg = document.getElementById("det-no-compatible-msg");

        if (compSelect) {
            compSelect.disabled = !hasCompatible;
            if (plan.ap_comparison_survey && hasCompatible) {
                compSelect.value = plan.ap_comparison_survey;
            }
        }
        if (evalBtn) evalBtn.disabled = !hasCompatible;
        if (noCompatibleMsg) noCompatibleMsg.classList.toggle("d-none", hasCompatible);
    }

    const pct = Math.round(Number(plan.ap_progress_pct || 0));
    setTxt(
        "det-tasks-summary-text",
        `${plan.ap_completed_tasks || 0} de ${plan.ap_total_tasks || 0} acciones finalizadas (${
            plan.ap_overdue_tasks || 0
        } vencidas)`
    );
    setTxt("det-tasks-progress-pct", `${pct}%`);
    const bar = document.getElementById("det-tasks-progress-bar");
    if (bar) bar.style.width = `${pct}%`;

    const isClosed = ["Finalizado", "Cancelado"].includes(plan.ap_status);
    const tbody = document.getElementById("det-tasks-tbody");
    if (tbody) {
        const tasks = plan.tasks || [];
        if (tasks.length === 0) {
            tbody.innerHTML = `<tr><td colspan="7" class="text-center text-muted py-4">Este plan aún no tiene acciones registradas.</td></tr>`;
        } else {
            tbody.innerHTML = tasks
                .map((t) => {
                    const statusOpts = (state.filterOptions.task_statuses || [])
                        .map((st) => {
                            const stVal = getOptionId(st);
                            const stLbl = typeof st === "object" ? st.label || st.id : st;
                            return `<option value="${escapeHtml(stVal)}" ${
                                stVal === t.apt_status ? "selected" : ""
                            }>${escapeHtml(stLbl)}</option>`;
                        })
                        .join("");

                    const comments = Array.isArray(t.comments) ? t.comments : [];
                    const isNotesOpen = state.openNoteTaskNames.has(t.name);
                    const notesListHtml =
                        comments.length > 0
                            ? comments
                                  .map(
                                      (c) => `
                                        <div class="ap-note-item">
                                            <div class="ap-note-meta">
                                                <span class="ap-note-author">${escapeHtml(c.author)}</span>
                                                <span>${escapeHtml(c.creation_formatted || "")}</span>
                                            </div>
                                            <div class="ap-note-content">${escapeHtml(c.content)}</div>
                                        </div>
                                    `
                                  )
                                  .join("")
                            : `<p class="text-muted small mb-0">Sin notas o comentarios todavía.</p>`;

                    return `
                        <tr>
                            <td class="ap-cell-plan">
                                <div class="ap-plan-primary">${escapeHtml(t.apt_title)}</div>
                            </td>
                            <td class="ap-cell-wrap">${escapeHtml(t.apt_expected_result || "-")}</td>
                            <td class="ap-cell-wrap">${escapeHtml(t.apt_required_support || "-")}</td>
                            <td class="ap-cell-text">${escapeHtml(t.responsible_name)}</td>
                            <td class="ap-cell-date">${escapeHtml(t.apt_due_date_formatted)}</td>
                            <td>
                                <select
                                    class="ap-select-box ap-detail-task-status"
                                    data-task-name="${escapeHtml(t.name)}"
                                    ${isClosed ? "disabled" : ""}>
                                    ${statusOpts}
                                </select>
                            </td>
                            <td>
                                <button
                                    type="button"
                                    class="ap-btn-notes ap-toggle-task-notes"
                                    data-task-name="${escapeHtml(t.name)}">
                                    <i class="fa fa-comment-o" aria-hidden="true"></i>
                                    <span>Notas (${comments.length})</span>
                                </button>
                            </td>
                        </tr>
                        <tr class="ap-task-notes-row ${isNotesOpen ? "" : "d-none"}" data-notes-row="${escapeHtml(t.name)}">
                            <td colspan="7">
                                <div class="ap-notes-panel">
                                    <div class="ap-notes-list">${notesListHtml}</div>
                                    <div class="ap-note-form">
                                        <textarea
                                            rows="2"
                                            class="ap-textarea-box ap-task-note-input"
                                            data-task-name="${escapeHtml(t.name)}"
                                            placeholder="Agrega una nota o comentario de seguimiento..."
                                            ${plan.ap_status === "Cancelado" ? "disabled" : ""}></textarea>
                                        <button
                                            type="button"
                                            class="ap-btn-primary ap-btn-save-task-note"
                                            data-task-name="${escapeHtml(t.name)}"
                                            ${plan.ap_status === "Cancelado" ? "disabled" : ""}>
                                            Guardar nota
                                        </button>
                                    </div>
                                </div>
                            </td>
                        </tr>
                    `;
                })
                .join("");
        }
    }
}

// Registra todos los listeners de eventos de las 3 vistas
function bindEvents() {
    const searchInput = document.getElementById("ap-filter-search");
    const clearSearchBtn = document.getElementById("ap-search-clear");
    const debouncedSearch = debounce((val) => {
        state.filters.search = val.trim();
        fetchDashboardData();
    }, DEBOUNCE_DELAY_MS);

    if (searchInput) {
        searchInput.addEventListener("input", (e) => {
            const val = e.target.value || "";
            if (clearSearchBtn) clearSearchBtn.classList.toggle("d-none", val.length === 0);
            debouncedSearch(val);
        });
    }

    if (clearSearchBtn && searchInput) {
        clearSearchBtn.addEventListener("click", () => {
            searchInput.value = "";
            clearSearchBtn.classList.add("d-none");
            state.filters.search = "";
            fetchDashboardData();
        });
    }

    const filterMap = {
        "ap-filter-status": "status",
        "ap-filter-goal-status": "goal_status",
        "ap-filter-responsible": "responsible",
        "ap-filter-category": "category",
        "ap-filter-priority": "priority",
        "ap-filter-survey": "origin_survey",
        "ap-filter-year": "year",
    };

    Object.entries(filterMap).forEach(([id, key]) => {
        const el = document.getElementById(id);
        if (el) {
            el.addEventListener("change", (e) => {
                state.filters[key] = e.target.value || "";
                fetchDashboardData();
            });
        }
    });

    document.querySelectorAll(".ap-kpi-card[data-kpi-filter]").forEach((card) => {
        card.addEventListener("click", () => {
            const key = card.dataset.kpiFilter;
            const val = card.dataset.kpiValue;
            const nextVal = state.filters[key] === val ? "" : val;
            state.filters[key] = nextVal;

            if (key === "status") {
                const sEl = document.getElementById("ap-filter-status");
                if (sEl) sEl.value = nextVal;
            } else if (key === "goal_status") {
                const gEl = document.getElementById("ap-filter-goal-status");
                if (gEl) gEl.value = nextVal;
            }
            fetchDashboardData();
        });
    });

    document.getElementById("btn-reset-filters")?.addEventListener("click", resetAllFilters);
    document.getElementById("btn-empty-clear-filters")?.addEventListener("click", resetAllFilters);
    document.getElementById("btn-new-action-plan")?.addEventListener("click", openWizardForCreate);
    document.getElementById("btn-empty-new-plan")?.addEventListener("click", openWizardForCreate);

    const tbody = document.getElementById("ap-table-body");
    if (tbody) {
        tbody.addEventListener("click", (e) => {
            const row = e.target.closest(".ap-table-row");
            if (row && row.dataset.planName) openPlanDetail(row.dataset.planName);
        });
    }

    document.getElementById("btn-wizard-cancel")?.addEventListener("click", () => switchView("dashboard"));
    document.getElementById("wizard-breadcrumb-back")?.addEventListener("click", (e) => {
        e.preventDefault();
        switchView("dashboard");
    });

    document.getElementById("btn-wizard-prev")?.addEventListener("click", () => {
        captureCurrentStepInputs();
        if (state.wizard.step > 1) setWizardStep(state.wizard.step - 1);
    });

    document.getElementById("btn-wizard-next")?.addEventListener("click", async () => {
        if (!validateWizardStep(state.wizard.step)) return;
        if (state.wizard.step === 2) {
            await refreshWizardInitialScore();
        }
        if (state.wizard.step < 5) setWizardStep(state.wizard.step + 1);
    });

    document.getElementById("btn-wizard-submit")?.addEventListener("click", submitWizardPlan);

    // Popover flotante de búsqueda de responsables (Paso 1 y Paso 4)
    const planRespTrigger = document.getElementById("wiz-responsible-trigger");
    if (planRespTrigger) {
        planRespTrigger.addEventListener("click", () => {
            openResponsiblePopover(planRespTrigger, state.wizard.ap_responsible, (id) => {
                state.wizard.ap_responsible = id;
                updatePlanResponsibleTriggerUI(id);
            });
        });
    }

    const popoverSearchInput = document.getElementById("ap-resp-popover-search");
    if (popoverSearchInput) {
        popoverSearchInput.addEventListener("input", (e) => {
            const selectedId = activeResponsiblePicker ? activeResponsiblePicker.selectedId : "";
            renderResponsiblePopoverList(e.target.value, selectedId);
        });
    }

    const popoverListEl = document.getElementById("ap-resp-popover-list");
    if (popoverListEl) {
        popoverListEl.addEventListener("mousedown", (e) => {
            const opt = e.target.closest(".ap-combobox-option");
            if (!opt || !activeResponsiblePicker) return;
            e.preventDefault();
            const id = opt.dataset.respId || "";
            const label = opt.dataset.respLabel || "";
            const onSelect = activeResponsiblePicker.onSelect;
            closeResponsiblePopover();
            if (typeof onSelect === "function") onSelect(id, label);
        });
    }

    // Cerrar popover al hacer clic fuera, presionar Escape o cambiar tamaño de ventana
    document.addEventListener("click", (e) => {
        if (!activeResponsiblePicker) return;
        if (!e.target.closest("#ap-resp-popover") && !e.target.closest(".ap-combobox-trigger")) {
            closeResponsiblePopover();
        }
    });

    document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && activeResponsiblePicker) {
            closeResponsiblePopover();
        }
    });

    window.addEventListener("resize", () => {
        if (activeResponsiblePicker) closeResponsiblePopover();
    });

    window.addEventListener(
        "scroll",
        (e) => {
            if (activeResponsiblePicker && e.target !== popoverListEl) {
                positionResponsiblePopover(activeResponsiblePicker.triggerEl);
            }
        },
        true
    );

    // Al cambiar la medición se reinician Tema, Dimensión y Pregunta y se cargan los de esa medición
    document.getElementById("wiz-survey")?.addEventListener("change", (e) => {
        const w = state.wizard;
        w.ap_origin_survey = e.target.value || "";
        w.ap_topic = "";
        w.ap_topic_label = "";
        w.ap_dimension = "";
        w.ap_dimension_label = "";
        w.ap_question = "";
        w.ap_question_label = "";
        loadScopeCatalogForSurvey(w.ap_origin_survey);
    });

    // Al cambiar tipo de alcance (opcional) se reinician los selectores dependientes
    document.getElementById("wiz-scope-type")?.addEventListener("change", (e) => {
        const w = state.wizard;
        w.ap_scope_type = e.target.value || "";
        w.ap_topic = "";
        w.ap_topic_label = "";
        w.ap_dimension = "";
        w.ap_dimension_label = "";
        w.ap_question = "";
        w.ap_question_label = "";

        const topicEl = document.getElementById("wiz-topic");
        if (topicEl) topicEl.value = "";

        filterAndRenderDimensionsSelect();
        filterAndRenderQuestionsSelect();
        updateScopeSelectorsVisibility();
        refreshWizardInitialScore();
    });

    // Al cambiar Tema (nivel superior) se abren y filtran las Dimensiones y Preguntas de ese Tema
    document.getElementById("wiz-topic")?.addEventListener("change", (e) => {
        const w = state.wizard;
        w.ap_topic = e.target.value || "";
        w.ap_topic_label = w.ap_topic
            ? findLabelById(w.scopeCatalog.allTopics || [], w.ap_topic)
            : "";
        w.ap_dimension = "";
        w.ap_dimension_label = "";
        w.ap_question = "";
        w.ap_question_label = "";

        filterAndRenderDimensionsSelect();
        filterAndRenderQuestionsSelect();
        updateScopeSelectorsVisibility();
        refreshWizardInitialScore();
    });

    // Al cambiar Dimensión (hija de Tema) se reinicia y filtra Pregunta
    document.getElementById("wiz-dimension")?.addEventListener("change", (e) => {
        const w = state.wizard;
        w.ap_dimension = e.target.value || "";
        w.ap_dimension_label = w.ap_dimension
            ? findLabelById(w.scopeCatalog.allDimensions || w.scopeCatalog.dimensions || [], w.ap_dimension)
            : "";
        w.ap_question = "";
        w.ap_question_label = "";

        filterAndRenderQuestionsSelect();
        refreshWizardInitialScore();
    });

    // Al seleccionar una pregunta se sincronizan su Dimensión y Tema cuando aplica
    document.getElementById("wiz-question")?.addEventListener("change", (e) => {
        const w = state.wizard;
        w.ap_question = e.target.value || "";
        const allQuestions = w.scopeCatalog.allQuestions || w.scopeCatalog.questions || [];
        const qObj = allQuestions.find((q) => q.id === w.ap_question);
        if (qObj) {
            w.ap_question_label = qObj.label || w.ap_question;
            if (!w.ap_topic && qObj.topic) {
                w.ap_topic = qObj.topic;
                w.ap_topic_label =
                    qObj.topic_label ||
                    findLabelById(w.scopeCatalog.allTopics || [], qObj.topic);
            }
            if (!w.ap_dimension && qObj.dimension) {
                w.ap_dimension = qObj.dimension;
                w.ap_dimension_label =
                    qObj.dimension_label ||
                    findLabelById(w.scopeCatalog.allDimensions || [], qObj.dimension);
            } else if (w.ap_dimension && qObj.dimension_label) {
                w.ap_dimension_label = qObj.dimension_label;
            }
        } else {
            w.ap_question_label = "";
        }
        refreshWizardInitialScore();
    });

    // Selección de tipo de meta mediante tarjetas (Cuantitativa / Cualitativa / Sin meta)
    document.getElementById("wiz-goal-type-cards")?.addEventListener("click", (e) => {
        const card = e.target.closest(".ap-goal-type-card");
        if (!card) return;

        const nextGoalType = card.dataset.goalType || "";
        state.wizard.ap_goal_type = nextGoalType;
        updateGoalTypeVisibility();

        if (nextGoalType === "Cuantitativa") {
            renderWizardGoalPreview();
        } else if (nextGoalType === "Cualitativa") {
            document.getElementById("wiz-qualitative-goal")?.focus();
        }
    });

    document.getElementById("wiz-qualitative-goal")?.addEventListener("input", (e) => {
        state.wizard.ap_qualitative_goal = e.target.value || "";
    });

    document.getElementById("wiz-target-score")?.addEventListener("input", (e) => {
        state.wizard.ap_target_score = Number(e.target.value || 0);
        renderWizardGoalPreview();
    });

    document.getElementById("btn-add-task-row")?.addEventListener("click", () => {
        state.wizard.tasks.push({
            apt_title: "",
            apt_expected_result: "",
            apt_required_support: "",
            apt_responsible: state.wizard.ap_responsible || "",
            apt_due_date: state.wizard.ap_target_date || getTodayIso(),
            apt_status: getOptionId((state.filterOptions.task_statuses || [])[0]) || "Pendiente",
        });
        renderWizardTasksTable();
    });

    const wizTasksTbody = document.getElementById("wiz-tasks-tbody");
    if (wizTasksTbody) {
        wizTasksTbody.addEventListener("input", (e) => {
            const idx = Number(e.target.dataset.idx);
            if (Number.isNaN(idx) || !state.wizard.tasks[idx]) return;
            if (e.target.classList.contains("ap-task-input-title")) {
                state.wizard.tasks[idx].apt_title = e.target.value;
            } else if (e.target.classList.contains("ap-task-input-result")) {
                state.wizard.tasks[idx].apt_expected_result = e.target.value;
            } else if (e.target.classList.contains("ap-task-input-support")) {
                state.wizard.tasks[idx].apt_required_support = e.target.value;
            } else if (e.target.classList.contains("ap-task-input-date")) {
                state.wizard.tasks[idx].apt_due_date = e.target.value;
            }
        });

        wizTasksTbody.addEventListener("change", (e) => {
            const idx = Number(e.target.dataset.idx);
            if (Number.isNaN(idx) || !state.wizard.tasks[idx]) return;
            if (e.target.classList.contains("ap-task-select-status")) {
                state.wizard.tasks[idx].apt_status = e.target.value;
            }
        });

        wizTasksTbody.addEventListener("click", (e) => {
            const respTrigger = e.target.closest(".ap-task-resp-trigger");
            if (respTrigger) {
                const idx = Number(respTrigger.dataset.idx);
                if (Number.isNaN(idx) || !state.wizard.tasks[idx]) return;
                openResponsiblePopover(respTrigger, state.wizard.tasks[idx].apt_responsible, (id, label) => {
                    state.wizard.tasks[idx].apt_responsible = id;
                    const textEl = respTrigger.querySelector(".ap-combobox-trigger-text");
                    if (textEl) {
                        textEl.textContent = label || "Asignar responsable";
                        textEl.classList.toggle("is-placeholder", !id);
                    }
                });
                return;
            }

            const btn = e.target.closest("[data-remove-idx]");
            if (!btn) return;
            const idx = Number(btn.dataset.removeIdx);
            const rowTask = state.wizard.tasks[idx];
            if (rowTask && (rowTask.apt_title || "").trim() !== "") {
                const confirmed = window.confirm("¿Deseas eliminar esta acción del plan?");
                if (!confirmed) return;
            }
            closeResponsiblePopover();
            state.wizard.tasks.splice(idx, 1);
            renderWizardTasksTable();
        });
    }

    document.getElementById("detail-breadcrumb-back")?.addEventListener("click", (e) => {
        e.preventDefault();
        fetchDashboardData();
        switchView("dashboard");
    });

    document.getElementById("btn-detail-edit")?.addEventListener("click", () => {
        if (state.currentDetail && state.currentDetail.plan) {
            openWizardForEdit(state.currentDetail.plan);
        }
    });

    document.getElementById("det-change-status")?.addEventListener("change", async (e) => {
        const plan = state.currentDetail?.plan;
        if (!plan) return;
        const nextStatus = e.target.value;

        if (nextStatus === "Cancelado") {
            const confirmed = window.confirm(
                "¿Estás seguro de que deseas cancelar este plan de acción? Una vez cancelado, sus acciones quedarán bloqueadas para edición."
            );
            if (!confirmed) {
                e.target.value = plan.ap_status;
                return;
            }
        }

        try {
            const updated = await callBackend(
                "update_plan_status",
                { plan_name: plan.name, new_status: nextStatus },
                "POST"
            );
            if (updated && updated.plan) {
                state.currentDetail = updated;
                renderPlanDetailView(updated.plan, updated.compatible_surveys || []);
                showNotification("Estado del plan actualizado.", "success");
            }
        } catch (err) {
            e.target.value = plan.ap_status;
            showNotification("No fue posible cambiar el estado del plan.", "error");
        }
    });

    const detTasksTbody = document.getElementById("det-tasks-tbody");
    if (detTasksTbody) {
        detTasksTbody.addEventListener("change", async (e) => {
            if (!e.target.classList.contains("ap-detail-task-status")) return;
            const plan = state.currentDetail?.plan;
            const taskName = e.target.dataset.taskName;
            if (!plan || !taskName) return;
            try {
                const updated = await callBackend(
                    "update_task_status",
                    { plan_name: plan.name, task_name: taskName, new_status: e.target.value },
                    "POST"
                );
                if (updated && updated.plan) {
                    state.currentDetail = updated;
                    renderPlanDetailView(updated.plan, updated.compatible_surveys || []);
                    showNotification("Estado de la acción actualizado.", "success");
                }
            } catch (err) {
                showNotification("No se pudo actualizar la acción.", "error");
            }
        });

        // Abrir/cerrar notas y guardar nuevos comentarios en acciones del detalle
        detTasksTbody.addEventListener("click", async (e) => {
            const toggleBtn = e.target.closest(".ap-toggle-task-notes");
            if (toggleBtn) {
                const taskName = toggleBtn.dataset.taskName;
                if (!taskName) return;
                if (state.openNoteTaskNames.has(taskName)) {
                    state.openNoteTaskNames.delete(taskName);
                } else {
                    state.openNoteTaskNames.add(taskName);
                }
                const notesRow = detTasksTbody.querySelector(`tr[data-notes-row="${CSS.escape(taskName)}"]`);
                if (notesRow) {
                    notesRow.classList.toggle("d-none", !state.openNoteTaskNames.has(taskName));
                }
                return;
            }

            const saveBtn = e.target.closest(".ap-btn-save-task-note");
            if (saveBtn) {
                const plan = state.currentDetail?.plan;
                const taskName = saveBtn.dataset.taskName;
                if (!plan || !taskName) return;

                const inputEl = detTasksTbody.querySelector(
                    `.ap-task-note-input[data-task-name="${CSS.escape(taskName)}"]`
                );
                const commentText = (inputEl?.value || "").trim();
                if (!commentText) {
                    showNotification("Escribe una nota o comentario antes de guardar.", "error");
                    return;
                }

                saveBtn.disabled = true;
                try {
                    const updated = await callBackend(
                        "add_task_comment",
                        { plan_name: plan.name, task_name: taskName, comment_text: commentText },
                        "POST"
                    );
                    if (updated && updated.plan) {
                        state.currentDetail = updated;
                        state.openNoteTaskNames.add(taskName);
                        renderPlanDetailView(updated.plan, updated.compatible_surveys || []);
                        showNotification("Nota agregada correctamente.", "success");
                    }
                } catch (err) {
                    showNotification("No fue posible guardar la nota.", "error");
                } finally {
                    saveBtn.disabled = false;
                }
            }
        });
    }

    document.getElementById("btn-evaluate-impact")?.addEventListener("click", async () => {
        const plan = state.currentDetail?.plan;
        const compSurvey = document.getElementById("det-comparison-survey")?.value;
        if (!plan || !compSurvey) {
            showNotification("Aún no hay una medición compatible disponible para evaluar la meta.", "error");
            return;
        }
        try {
            const updated = await callBackend(
                "evaluate_plan_impact",
                { plan_name: plan.name, comparison_survey: compSurvey },
                "POST"
            );
            if (updated && updated.plan) {
                state.currentDetail = updated;
                renderPlanDetailView(updated.plan, updated.compatible_surveys || []);
                showNotification("Evaluación de impacto completada.", "success");
            }
        } catch (err) {
            showNotification("No fue posible evaluar la meta con la medición seleccionada.", "error");
        }
    });
}

// Punto de entrada al cargar el DOM
function initActionPlanApp() {
    loadPreloadedContext();
    renderFilterCatalogs();
    renderKpis();
    renderPlansTable();
    bindEvents();
}

if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initActionPlanApp);
} else {
    initActionPlanApp();
}