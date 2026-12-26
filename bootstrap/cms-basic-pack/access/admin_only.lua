--- Admin-only access.
--- v1 ships exactly one login user (the company admin, rendered by the
--- instance factory); there is no role field on the default users
--- collection, so authenticated == admin here. Tighten if roles arrive.
return crap.any.access(function(context)
    return context.user ~= nil
end)
