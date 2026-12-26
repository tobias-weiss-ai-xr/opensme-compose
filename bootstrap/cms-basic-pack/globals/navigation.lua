--- Hauptnavigation: menu entries rendered in the site header.
--- Suggested entries for a basic company site:
---   Start (/) · Leistungen (/leistungen) · Produkte (/produkte)
---   Über uns (/ueber-uns) · Kontakt (/kontakt)
crap.globals.define("navigation", {
    access = {
        read = "access.anyone",
        update = "access.admin_only",
    },
    labels = { singular = "Hauptnavigation" },
    fields = {
        crap.fields.array({
            name = "items",
            admin = { label = "Menüpunkte", label_field = "label" },
            fields = {
                crap.fields.text({ name = "label", required = true, admin = { label = "Text" } }),
                crap.fields.text({
                    name = "href",
                    required = true,
                    admin = { label = "Ziel", placeholder = "/leistungen oder https://..." },
                }),
            },
        }),
    },
})
