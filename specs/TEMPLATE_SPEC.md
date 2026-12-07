# Spec: <Module Title>

## Objective
### Problem Statement
The problem the user/consumer faces, from their perspective.

### Solution
How this deep module solves the problem behind a small, stable interface.

### User Stories
1. As an `<actor>`, I want `<feature>`, so that `<benefit>`.

## Contracts & Tech Stack
### Deep Module Interface & Seams
- **Interface**: public signatures/endpoints/schemas, invariants, ordering constraints, and error modes.
- **Testing Seam & Adapters**: highest seam where callers and tests interact; real vs fake adapters at the seam.

### Implementation Decisions
- Architectural, schema, and API decisions (honoring `GLOSSARY.md` and `docs/adr/*.md`; avoid brittle internal file/snippet details).
- Pinned language, framework, and dependency versions.

## Commands
- Build: `<build command>`
- Test: `<test command>`
- Lint: `<lint command>`

## Project Structure
- `src/<module>/` — deep module implementation
- `tests/` — external-behavior tests across the module seam

## Testing Strategy
### Testing Decisions
- Test **external behavior** through the module's seam/interface (never internal implementation details).
- Specify real vs in-memory/fake adapters, edge cases, and prior art in the codebase.

## Boundaries
- **Out of Scope**: explicit features/behaviors deferred or excluded from this module.
- **Always**: run tests before handoff, validate inputs, preserve public contracts and `GLOSSARY.md` terms.
- **Ask first**: modifying shared database schemas, changing seams, or adding new dependencies.
- **Never**: commit secrets, edit `.github/workflows/`, or skip/delete failing tests.

## Success Criteria
- **AC-1** WHEN `<event>` THE SYSTEM SHALL `<observable behavior across seam>`. Check: `<command>`
