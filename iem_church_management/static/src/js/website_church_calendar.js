/** @odoo-module ignore **/
(function () {
    "use strict";

    function start() {
        const root = document.getElementById("iem_church_calendar");
        if (!root) {
            return;
        }
        const buttons = [...root.querySelectorAll("[data-red-id]")];
        const errorBox = root.querySelector(".iem_calendar_error");
        const dialog = root.querySelector(".iem_calendar_dialog");
        const isMobile = window.matchMedia("(max-width: 767px)").matches;
        let redId = "";

        const calendar = new window.FullCalendar.Calendar(root.querySelector(".iem_calendar_view"), {
            locale: "es",
            height: "auto",
            initialView: isMobile ? "listMonth" : "dayGridMonth",
            headerToolbar: {
                left: "prev,next today",
                center: "title",
                right: "dayGridMonth,timeGridWeek,listMonth",
            },
            dayMaxEvents: 4,
            eventTimeFormat: { hour: "numeric", minute: "2-digit", hour12: true },
            events: {
                url: "/church/calendario/eventos",
                extraParams: () => ({ red_id: redId }),
                success: () => errorBox.classList.add("d-none"),
                failure: () => errorBox.classList.remove("d-none"),
            },
            eventClick: ({ event }) => showEvent(event),
        });

        function showEvent(event) {
            const format = { weekday: "long", day: "numeric", month: "long", year: "numeric" };
            if (!event.allDay) {
                Object.assign(format, { hour: "numeric", minute: "2-digit", hour12: true });
            }
            const setText = (selector, text) => {
                const element = dialog.querySelector(selector);
                element.textContent = text;
                element.classList.toggle("d-none", !text);
            };
            setText("#iem_calendar_dialog_title", event.title);
            setText(".iem_calendar_dialog_red", event.extendedProps.red);
            setText(".iem_calendar_dialog_date", event.formatRange(format));
            setText(".iem_calendar_dialog_location", event.extendedProps.location);
            dialog.showModal();
        }

        function selectRed(value) {
            redId = value;
            for (const button of buttons) {
                const selected = button.dataset.redId === value;
                button.classList.toggle("active", selected);
                button.setAttribute("aria-pressed", String(selected));
            }
        }

        for (const button of buttons) {
            button.addEventListener("click", () => {
                selectRed(button.dataset.redId);
                calendar.refetchEvents();
                // Keep the filter in the address so the link can be shared.
                const url = new URL(window.location.href);
                if (redId) {
                    url.searchParams.set("red", redId);
                } else {
                    url.searchParams.delete("red");
                }
                window.history.replaceState(window.history.state, "", url);
            });
        }

        const requested = new URLSearchParams(window.location.search).get("red");
        if (requested && buttons.some((button) => button.dataset.redId === requested)) {
            selectRed(requested);
        }
        calendar.render();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
