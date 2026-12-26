--- Fußzeile: extra links (Impressum, Datenschutz) + optional text.
crap.globals.define("footer", {
    access = {
        read = "access.anyone",
        update = "access.admin_only",
    },
    labels = { singular = "Fußzeile" },
    fields = {
        crap.fields.array({
            name = "links",
            admin = { label = "Fußzeilen-Links", label_field = "label" },
            fields = {
                crap.fields.text({ name = "label", required = true, admin = { label = "Text" } }),
                crap.fields.text({
                    name = "href",
                    required = true,
                    admin = { label = "Ziel", placeholder = "/impressum" },
                }),
            },
        }),
        crap.fields.textarea({
            name = "text",
            admin = { label = "Fußzeilen-Text", rows = 2, placeholder = "z.B. © 2026 Meine Firma" },
        }),
    },
})
