# Versioned research publications within the existing collaboration boundary

Research spaces retain the existing exploration identity and audience. Scientific
definitions and published results use a typed immutable publication catalog with
exact-version references; execution attempts, campaign budgets and facility jobs
have separate mutable lifecycle records. This avoids duplicating ACL and version
logic across many nearly identical document tables while keeping scientific schema
validation explicit at publication boundaries. It also avoids conflating a task,
computation and scheduler job, which would make ambiguous outcomes and retries
impossible to represent honestly. SQLite/PostgreSQL and existing APIs remain
compatible; additive tables allow incremental adoption and data-preserving code
rollback. The catalog is not a substitute for checking each reference's scope or
for domain-expert approval of a scientific method.
