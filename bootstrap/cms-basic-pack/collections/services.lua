--- Leistungen (services) shown on the website.
crap.collections.define("services", {
    labels = { singular = "Leistung", plural = "Leistungen" },
    timestamps = true,
    admin = {
        use_as_title = "title",
        default_sort = "sort_order",
        list_searchable_fields = { "title" },
    },
    fields = {
        crap.fields.text({
            name = "title",
            required = true,
            admin = { label = "Titel" },
        }),
        crap.fields.text({
            name = "slug",
            required = true,
            unique = true,
            admin = { label = "URL-Pfad" },
            hooks = { before_validate = { "hooks.auto_slug" } },
        }),
        crap.fields.textarea({
            name = "summary",
            admin = { label = "Kurzbeschreibung", rows = 3, placeholder = "Ein Satz für die Übersichtsseite" },
        }),
        crap.fields.richtext({
            name = "description",
            admin = { label = "Beschreibung", rows = 8 },
        }),
        crap.fields.text({
            name = "price_hint",
            admin = { label = "Preisangabe (Text)", placeholder = "z.B. ab 99 €" },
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
