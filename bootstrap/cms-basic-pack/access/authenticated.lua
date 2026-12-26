--- Authenticated access: any logged-in user.
return crap.any.access(function(context)
    return context.user ~= nil
end)
