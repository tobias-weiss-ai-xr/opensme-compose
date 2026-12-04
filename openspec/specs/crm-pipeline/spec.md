# crm-pipeline Specification

## Purpose
Evidence-scored revenue-loop records (contacts, leads, opportunities) that
both the human panel and machine agents can read and write through the
authenticated API broker, so an AI-first small business can run its pipeline
inside the suite instead of in scattered threads and spreadsheets.

## Requirements

### Requirement: Lead records enforce the published evidence rubric
Every lead SHALL carry a source URL that resolves, integer scores 0–5 for
each published criterion, and a weighted total that the validator recomputes
from the criteria; a lead whose arithmetic or citation fails MUST be rejected
with a machine-readable error listing the offending fields.

#### Scenario: A scored lead is accepted
- **WHEN** a user or agent submits a lead with resolvable source, complete
  criterion scores and a weighted total equal to the published weights' sum
- **THEN** the lead is stored and listed with the identity of its submitter
  and the submission timestamp

#### Scenario: Fudged arithmetic is rejected
- **WHEN** a lead is submitted whose total differs from the recomputed
  weighted sum
- **THEN** the request fails with the expected recomputed value and the
  stored state is unchanged

### Requirement: Opportunities move through a closed stage machine
Opportunities SHALL progress only through the declared stages
(new → qualified → meeting → quote → won / lost), each transition recording
actor, timestamp and optional note; terminal stages MUST accept no further
transitions except explicit reopen by a human principal (never by an
agent-scoped token).

#### Scenario: Agent advances a stage
- **WHEN** an agent-authenticated caller advances an opportunity one legal
  step
- **THEN** the transition succeeds and the audit note contains exactly the
  authenticated agent identity

#### Scenario: Agents cannot reopen
- **WHEN** an agent-scoped token attempts to reopen a lost opportunity
- **THEN** the call is denied with a stable error code and no state change

### Requirement: Pipeline entities are first-class broker tools
The API broker SHALL expose list/create/transition operations for contacts,
leads and opportunities over its authenticated tool surface, subject to the
same CSRF and origin guards as existing proxied mutations, and every response
MUST be JSON with stable field names.

#### Scenario: Tool discovery includes pipeline
- **WHEN** an authenticated agent requests the broker's tool list
- **THEN** pipeline operations appear with schemas, and calling them honours
  the tenant's membership checks
