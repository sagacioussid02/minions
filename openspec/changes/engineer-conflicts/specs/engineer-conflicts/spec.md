## ADDED Requirements

### Requirement: Conflicts are analysed before they are resolved or escalated

#### Scenario: A PR falls behind and conflicts
- **WHEN** a PR conflicts with main
- **THEN** the crew writes what conflicts, why (the commits on both sides) and what resolving
  it solves
- **AND** either resolves it and the PR is verified again on its new head, or escalates it as
  a question carrying that analysis
