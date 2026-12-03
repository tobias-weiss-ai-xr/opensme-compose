## MODIFIED Requirements

### Requirement: Published tenant proof page from pipeline evidence
The deployment SHALL serve a read-only proof page (and a machine-readable
JSON twin) generated exclusively from artefacts the supply-chain pipeline
already produces: deployed component inventory with pinned versions and
digests, VEX posture (critical/high counts with open/justified split), last
attestation timestamp, and current self-monitor check states. The page MUST
state its own generation time, MUST degrade to an explicit staleness warning
rather than showing stale data as current, and MUST redact hostnames, IPs,
account identifiers and any secret-like values.

#### Scenario: Fresh evidence renders green
- **WHEN** the pipeline has published evidence younger than one full
  scheduled run and no un-triaged criticals on attested-live images
- **THEN** the proof page shows per-component status, the generation
  timestamp, and links to the human-readable field report

#### Scenario: Stale evidence is honest
- **WHEN** the newest artefact is older than the staleness budget
- **THEN** the page renders a visible staleness warning naming the oldest
  artefact's age and the JSON twin's freshness field reports it as stale

#### Scenario: Redaction is enforced by contract test
- **WHEN** the rendered page and its JSON twin are scanned by the
  redaction contract test
- **THEN** neither contains RFC1918 addresses, deployment hostnames, or
  values matching credential patterns
