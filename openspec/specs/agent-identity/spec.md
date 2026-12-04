# agent-identity Specification

## Purpose
Makes AI agents first-class members of a tenant: self-service issuance of
confidential machine credentials with scoped audiences and enforced model
spend budgets, so delegating work to an agent is an admin product action with
attribution, not an operator scripting task.

## Requirements

### Requirement: Admins issue agent credentials through the panel
A tenant admin SHALL be able to create a named agent principal that yields a
confidential OIDC client bound to the tenant's organisation, an audited
credential pair shown exactly once, and a revocation control; revocation
MUST stop further token issuance immediately and be reflected in the agent
directory.

#### Scenario: Create and revoke an agent
- **WHEN** an admin creates an agent, uses its credentials once, then revokes
  it
- **THEN** the directory lists the agent with created/last-used/revoked
  metadata and a subsequent token request fails with a stable error

#### Scenario: Secrets are not persisted in listings
- **WHEN** any principal lists agents
- **THEN** no response contains a client secret value, only masked display
  fields

### Requirement: Agent model spend is budget-enforced
Each agent principal SHALL be associated with a model-gateway key carrying a
monthly budget; requests beyond the budget MUST be refused by the gateway
with a quota error and the agent directory MUST show current-cycle spend.

#### Scenario: Budget exhausted mid-month
- **WHEN** an agent exceeds its configured monthly budget
- **THEN** further model calls fail with the gateway's quota error, the
  tenant's other principals are unaffected, and the directory shows the
  overage

### Requirement: Token exchange audience rules apply to agents
Agent tokens exchanged through the API broker MUST only reach service
audiences explicitly granted to that agent at creation time; requesting an
un-granted service audience fails with an authorization error naming the
missing grant.

#### Scenario: Granted service call succeeds
- **WHEN** an agent calls the broker route for a granted service
- **THEN** token exchange issues an audience-correct token and the proxied
  request proceeds under the broker's existing CSRF and origin guards

#### Scenario: Unganted service call is denied
- **WHEN** the same agent calls a route for a service it was not granted
- **THEN** the broker returns the authorization error without contacting the
  upstream service
