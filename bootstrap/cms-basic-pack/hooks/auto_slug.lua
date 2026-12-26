--- Field before_validate hook: generate slug from title/name if empty.
--- Referenced as "hooks.auto_slug" from pack collections.
return crap.any.field_hook(function(value, context)
    if value and value ~= "" then
        return value
    end

    local data = context.data or {}
    local source = data.title or data.name
    if not source or source == "" then
        return value
    end

    return crap.util.slugify(source)
end)
