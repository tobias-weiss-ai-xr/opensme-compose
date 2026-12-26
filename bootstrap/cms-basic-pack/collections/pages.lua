--- Company pages: Home, Leistungen-Overview, Impressum, Datenschutz, ...
--- DE-first (openSME basic bundle, locale DE-only in v1).
crap.collections.define("pages", {
    labels = { singular = "Seite", plural = "Seiten" },
    timestamps = true,
    versions = true,
    soft_delete = true,
    soft_delete_retention = "90d",
    admin = {
        use_as_title = "title",
        default_sort = "title",
        list_searchable_fields = { "title", "slug" },
    },
    fields = {
        crap.fields.text({
            name = "title",
            required = true,
            admin = { label = "Titel", placeholder = "z.B. Über uns" },
        }),
        crap.fields.text({
            name = "slug",
            required = true,
            unique = true,
            admin = {
                label = "URL-Pfad",
                description = "Pfad unter https://www.<domain>/ — z.B. 'ueber-uns'. 'home' ist die Startseite.",
            },
            hooks = { before_validate = { "hooks.auto_slug" } },
        }),
        crap.fields.richtext({
            name = "content",
            admin = { label = "Inhalt", rows = 12 },
        }),
        crap.fields.checkbox({
            name = "published",
            default_value = false,
            admin = { label = "Veröffentlicht", position = "sidebar" },
        }),
        crap.fields.number({
            name = "sort_order",
            default_value = 0,
            admin = { label = "Reihenfolge", position = "sidebar", step = "1" },
        }),
    },
    access = {
        read = "access.anyone",
        create = "access.authenticated",
        update = "access.authenticated",
        delete = "access.admin_only",
    },
})
