--- Site-wide settings: company identity, branding, Impressum facts.
--- The storefront renders Impressum/Datenschutz from these fields.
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
