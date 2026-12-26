--- Queued job: notify the company about a new website inquiry.
--- Recipient comes from the CRAP_INQUIRY_TO env var (rendered by the
--- instance factory / set in the compose env). Missing or empty
--- recipient → skip silently; the inquiry row itself always persists
--- and stays visible in the admin UI.
local M = {}

M.run = crap.any.job_handler(function(context)
    local data = context.data or {}
    local to = crap.env.get("CRAP_INQUIRY_TO")
    if not to or to == "" then
        crap.log.warn("process_inquiry: CRAP_INQUIRY_TO not set, skipping email (inquiry stays in admin)")
        return
    end

    local name = data.name or "Unbekannt"
    local email = data.email or ""
    crap.email.send({
        to = to,
        subject = "Neue Website-Anfrage von " .. name,
        html = string.format(
            "<h2>Neue Anfrage über die Website</h2>"
                .. "<p><strong>Name:</strong> %s</p>"
                .. "<p><strong>E-Mail:</strong> %s</p>"
                .. "<p><strong>Nachricht:</strong></p><p>%s</p>",
            name,
            email,
            data.message or "(ohne Text)"
        ),
    })
    crap.log.info("process_inquiry: notification sent to " .. to)
end)

return M
