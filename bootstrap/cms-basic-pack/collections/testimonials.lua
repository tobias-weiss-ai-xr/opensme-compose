--- Kundenstimmen (testimonials).
crap.collections.define("testimonials", {
    labels = { singular = "Kundenstimme", plural = "Kundenstimmen" },
    timestamps = true,
    admin = {
        use_as_title = "author",
        default_sort = "sort_order",
    },
    fields = {
        crap.fields.text({
            name = "author",
            required = true,
            admin = { label = "Autor/in" },
        }),
        crap.fields.text({
            name = "role",
            admin = { label = "Rolle / Firma" },
        }),
        crap.fields.textarea({
            name = "quote",
            required = true,
            admin = { label = "Zitat", rows = 4 },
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
