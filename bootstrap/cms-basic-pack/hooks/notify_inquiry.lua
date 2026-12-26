--- Collection after_change hook for inquiries: queue the email
--- notification job. Referenced as "hooks.notify_inquiry".
--- `unique = "process:" .. id` makes double-fires idempotent.
return crap.collections.inquiries.hook(function(context)
    if context.operation ~= "create" then
        return context
    end

    local data = context.data
    if not data or not data.id then
        return context
    end

    crap.jobs.queue("process_inquiry", {
        inquiry_id = data.id,
        name = data.name,
        email = data.email,
    }, {
        unique = "process_inquiry:" .. data.id,
    })
    return context
end)
