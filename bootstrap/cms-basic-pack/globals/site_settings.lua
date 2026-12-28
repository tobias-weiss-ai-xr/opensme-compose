--- Site-wide settings: company identity, branding, Impressum facts.
--- The storefront renders Impressum/Datenschutz from these fields.
---
--- GENERIC BOOTSTRAP: globals/*.lua load at boot into one Lua VM — the
--- identity block below adopts WEB_COMPANY_NAME (and CMS_CONTACT_EMAIL)
--- from the container environment ONCE, while company_name still holds
--- the scaffold placeholder. A later admin edit is never clobbered.
--- The env passthrough lives in services/cms.yml; the ansible role and
--- the instance factory both render it per tenant.
crap.globals.define("site_settings", {
    access = {
        read = "access.anyone",
        update = "access.admin_only",
    },
    labels = { singular = "Website-Einstellungen" },
    fields = {
        crap.fields.tabs({
            name = "settings_tabs",
            tabs = {
                {
                    label = "Allgemein",
                    fields = {
                        crap.fields.text({
                            name = "company_name",
                            required = true,
                            default_value = "Meine Firma",
                            admin = { label = "Firmenname" },
                        }),
                        crap.fields.text({
                            name = "tagline",
                            admin = { label = "Slogan", placeholder = "Ein Satz, der sagt, was Sie tun" },
                        }),
                        crap.fields.email({
                            name = "contact_email",
                            admin = { label = "Kontakt-E-Mail" },
                        }),
                        crap.fields.text({
                            name = "phone",
                            admin = { label = "Telefon" },
                        }),
                        crap.fields.textarea({
                            name = "address",
                            admin = { label = "Adresse", rows = 3 },
                        }),
                    },
                },
                {
                    label = "Design",
                    fields = {
                        crap.fields.text({
                            name = "primary_color",
                            default_value = "#1d4ed8",
                            admin = { label = "Akzentfarbe", placeholder = "#1d4ed8" },
                        }),
                        crap.fields.upload({
                            name = "logo",
                            relationship = { collection = "media" },
                            admin = { label = "Logo" },
                        }),
                    },
                },
                {
                    label = "Impressum",
                    fields = {
                        crap.fields.text({
                            name = "managing_director",
                            admin = { label = "Vertreten durch (Geschäftsführung)" },
                        }),
                        crap.fields.text({
                            name = "commercial_register",
                            admin = { label = "Handelsregister", placeholder = "z.B. Amtsgericht X, HRB 12345" },
                        }),
                        crap.fields.text({
                            name = "vat_id",
                            admin = { label = "USt-IdNr.", placeholder = "DE123456789" },
                        }),
                        crap.fields.text({
                            name = "legal_note",
                            admin = {
                                label = "Rechtlicher Zusatz",
                                description = "z.B. Zuständige Aufsichtsbehörde / Kammer",
                            },
                        }),
                    },
                },
            },
        }),
    },
})

-- Identity adoption (generic bootstrap): while the scaffold placeholder
-- still stands, take the company name/contact from the environment.
-- Runs at boot, BEFORE the admin ever opens /admin, so a fresh instance
-- never shows "Meine Firma". Guarded against clobbering: the name is
-- only taken while it is nil, empty or still the scaffold default — any
-- admin edit (a real company name) always wins.
-- The RUNTIME API (crap.globals.get/update, crap.env, crap.log) exists
-- only in the SERVE runtime. The CLI (crap-cms user create/list —
-- cms-seed.sh's idempotent logins) validates globals with a smaller
-- sandbox where the runtime API is entirely absent — guard, or every
-- CLI command dies with "attempt to call a nil value (field 'get')".
if crap.globals == nil or type(crap.globals.get) ~= "function" then
    return
end
local settings = crap.globals.get("site_settings")
if settings ~= nil then
    local cn = settings.company_name
    if cn == nil or cn == "" or cn == "Meine Firma" then
        local env_name = ""
        if crap.env ~= nil and type(crap.env.get) == "function" then
            env_name = crap.env.get("WEB_COMPANY_NAME") or ""
        end
        if env_name ~= "" and env_name ~= cn then
            -- pcall: a boot-time write must never crash the CMS — degrade
            -- to a log line and leave the scaffold in place instead.
            local ok, err = pcall(crap.globals.update, "site_settings",
                                  { company_name = env_name })
            if ok then
                crap.log.info("site_settings: adopted company name from WEB_COMPANY_NAME")
            else
                crap.log.warn("site_settings: company-name adoption failed: " .. tostring(err))
            end
        end
    end
end
local settings = crap.globals.get("site_settings")
if settings ~= nil and (settings.contact_email == nil or settings.contact_email == "") then
    local env_mail = ""
    if crap.env ~= nil and type(crap.env.get) == "function" then
        env_mail = crap.env.get("CMS_CONTACT_EMAIL") or ""
    end
    if env_mail ~= "" then
        local ok, err = pcall(crap.globals.update, "site_settings",
                              { contact_email = env_mail })
        if ok then
            crap.log.info("site_settings: adopted contact email from CMS_CONTACT_EMAIL")
        else
            crap.log.warn("site_settings: contact-email adoption failed: " .. tostring(err))
        end
    end
end
