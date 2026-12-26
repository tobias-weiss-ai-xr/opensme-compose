--- Kontaktanfragen aus dem Website-Formular.
--- create = anyone (the public contact form), read = authenticated
--- (the admin sees them in the CMS backend UI).
crap.collections.define("inquiries", {
    labels = { singular = "Anfrage", plural = "Anfragen" },
    timestamps = true,
    admin = {
        use_as_title = "name",
        default_sort = "-created_at",
        list_searchable_fields = { "name", "email" },
    },
    fields = {
        crap.fields.text({
            name = "name",
            required = true,
            admin = { label = "Name" },
        }),
        crap.fields.email({
            name = "email",
            required = true,
            admin = { label = "E-Mail" },
        }),
        crap.fields.text({
            name = "phone",
            admin = { label = "Telefon" },
        }),
        crap.fields.textarea({
            name = "message",
            required = true,
            admin = { label = "Nachricht", rows = 6 },
        }),
        crap.fields.checkbox({
            name = "done",
            default_value = false,
            admin = { label = "Erledigt", position = "sidebar" },
        }),
    },
    hooks = {
        after_change = { "hooks.notify_inquiry" },
    },
    access = {
        read = "access.authenticated",
        create = "access.anyone",
        update = "access.authenticated",
        delete = "access.admin_only",
    },
})
