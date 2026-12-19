/** @odoo-module **/

function initTaskCalendar() {
    const calendarEl = document.getElementById("task_calendar");
    if (!calendarEl || typeof FullCalendar === "undefined") {
        return;
    }
    const projectId = calendarEl.dataset.projectId;
    const statusEl = document.getElementById("calendar_status");

    const calendar = new FullCalendar.Calendar(calendarEl, {
        initialView: "dayGridMonth",
        headerToolbar: { left: "prev,next today", center: "title", right: "dayGridMonth" },
        locale: "es",
        buttonText: { today: "Hoy", month: "Mes", week: "Semana", day: "Día" },
        events(fetchInfo, successCallback, failureCallback) {
            fetch(`/my/projects/${projectId}/calendar/events`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    jsonrpc: "2.0",
                    method: "call",
                    params: {
                        start: fetchInfo.start.toISOString(),
                        end: fetchInfo.end.toISOString(),
                    },
                }),
            })
                .then((response) => {
                    if (!response.ok) {
                        throw new Error(`Error HTTP: ${response.status}`);
                    }
                    return response.json();
                })
                .then((data) => {
                    if (data.error) {
                        throw new Error(data.error.data?.message || data.error.message);
                    }
                    successCallback(data.result || []);
                })
                .catch(failureCallback);
        },
        eventClick(info) {
            info.jsEvent.preventDefault();
            window.location.href = info.event.url || `/my/projects/${projectId}/task/${info.event.id}`;
        },
        eventDidMount(info) {
            const props = info.event.extendedProps;
            info.el.setAttribute("title", `${info.event.title}\n${props.fecha_publicacion || ""}\n${props.estado || ""}`);
        },
        loading(isLoading) {
            if (!statusEl) {
                return;
            }
            statusEl.textContent = isLoading ? "Cargando publicaciones..." : "";
            statusEl.className = isLoading ? "alert alert-warning" : "d-none";
        },
    });
    calendar.render();
}

if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initTaskCalendar);
} else {
    initTaskCalendar();
}
