--- Produkte (basic shop): buy button links to a Stripe Payment Link
--- created in the company's Invoice Ninja gateway — no secrets, no
--- cart, no PCI surface in the storefront.
crap.collections.define("products", {
    labels = { singular = "Produkt", plural = "Produkte" },
    timestamps = true,
    admin = {
        use_as_title = "name",
        default_sort = "sort_order",
        list_searchable_fields = { "name" },
    },
    fields = {
        crap.fields.text({
            name = "name",
            required = true,
            admin = { label = "Name" },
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
            admin = { label = "Kurzbeschreibung", rows = 3 },
        }),
        crap.fields.richtext({
            name = "description",
            admin = { label = "Beschreibung", rows = 8 },
        }),
        crap.fields.number({
            name = "price_eur",
            min = 0,
            admin = {
                label = "Preis (EUR)",
                description = "Nur Anzeige — abgerechnet wird über den Stripe-Zahlungslink",
                step = "0.01",
            },
        }),
        crap.fields.upload({
            name = "image",
            relationship = { collection = "media" },
            admin = { label = "Produktbild" },
        }),
        crap.fields.text({
            name = "payment_link_url",
            admin = {
                label = "Stripe-Zahlungslink",
                description = "Payment Link aus Invoice Ninja (Stripe), z.B. https://buy.stripe.tld/...",
            },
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
