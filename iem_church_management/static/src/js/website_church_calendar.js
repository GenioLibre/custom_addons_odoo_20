/** @odoo-module ignore **/
(function () {
    "use strict";

    function start() {
        const root = document.getElementById("iem_church_calendar");
        if (!root) {
            return;
        }
        const buttons = [...root.querySelectorAll("[data-calendar-id]")];
        const errorBox = root.querySelector(".iem_calendar_error");
        const dialog = root.querySelector(".iem_calendar_dialog");
        const isMobile = window.matchMedia("(max-width: 767px)").matches;
        let calendarId = "";

        const calendar = new window.FullCalendar.Calendar(root.querySelector(".iem_calendar_view"), {
            locale: "es",
            height: "auto",
            initialView: isMobile ? "listMonth" : "dayGridMonth",
            headerToolbar: {
                left: "title",
                center: "",
                // Seven columns with hours do not fit on a phone.
                right: isMobile
                    ? "today prev,next dayGridMonth,listMonth"
                    : "today prev,next dayGridMonth,timeGridWeek,listMonth",
            },
            fixedWeekCount: false,
            dayMaxEvents: 3,
            moreLinkContent: ({ num }) => (isMobile ? `+${num}` : `+${num} más`),
            listDayFormat: { weekday: "long", day: "numeric", month: "long" },
            listDaySideFormat: false,
            eventDisplay: "block",
            eventInteractive: true,
            eventTimeFormat: { hour: "numeric", minute: "2-digit", hour12: true },
            slotLabelFormat: { hour: "numeric", hour12: true },
            scrollTime: "07:00:00",
            views: {
                dayGridMonth: { displayEventEnd: false },
                timeGridWeek: { displayEventEnd: false, dayHeaderFormat: { weekday: "short", day: "numeric" } },
                listMonth: { displayEventEnd: !isMobile },
            },
            // FullCalendar has no height per view: only the week scrolls, starting in the morning.
            datesSet: ({ view }) => {
                const height = view.type === "timeGridWeek" ? 680 : "auto";
                if (calendar.getOption("height") !== height) {
                    calendar.setOption("height", height);
                    window.requestAnimationFrame(() => calendar.scrollToTime("07:00:00"));
                }
            },
            eventDidMount: ({ event, el }) => {
                el.style.setProperty("--iem-calendar-color", event.extendedProps.calendarColor);
            },
            events: {
                url: "/church/calendario/eventos",
                extraParams: () => ({ calendar_id: calendarId }),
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
                (element.closest("[data-detail]") || element).classList.toggle("d-none", !text);
            };
            dialog.style.setProperty("--iem-calendar-color", event.extendedProps.calendarColor);
            setText("#iem_calendar_dialog_title", event.title);
            setText(".iem_calendar_dialog_name", event.extendedProps.calendar);
            setText(".iem_calendar_dialog_date", event.formatRange(format));
            setText(".iem_calendar_dialog_location", event.extendedProps.location);
            dialog.showModal();
        }

        // A click on the dialog element itself is a click on its backdrop.
        dialog.addEventListener("click", (ev) => {
            if (ev.target === dialog) {
                dialog.close();
            }
        });

        function selectCalendar(value) {
            calendarId = value;
            for (const button of buttons) {
                const selected = button.dataset.calendarId === value;
                button.classList.toggle("active", selected);
                button.setAttribute("aria-pressed", String(selected));
            }
        }

        for (const button of buttons) {
            button.addEventListener("click", () => {
                selectCalendar(button.dataset.calendarId);
                calendar.refetchEvents();
                // Keep the filter in the address so the link can be shared.
                const url = new URL(window.location.href);
                if (calendarId) {
                    url.searchParams.set("calendario", calendarId);
                } else {
                    url.searchParams.delete("calendario");
                }
                window.history.replaceState(window.history.state, "", url);
            });
        }

        const requested = new URLSearchParams(window.location.search).get("calendario");
        if (requested && buttons.some((button) => button.dataset.calendarId === requested)) {
            selectCalendar(requested);
        }
        calendar.render();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
