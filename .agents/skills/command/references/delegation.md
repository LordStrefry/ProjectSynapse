# Delegation

Route by scope, dependencies, expertise, risk, the amount of context to transfer, and expected review effort. Only parallelize independent assignments with separate ownership or read-only work.

Count each meaningful factor once: dependencies that constrain sequencing, multiple technical domains, uncertainty that could change the outcome, worthwhile parallel work, and substantial verification. For routine work, choose ECO with zero factors, STANDARD with one or two, and COMMAND with three or more. Major trade-offs and consequential choices select COMMAND by default and trigger the boardroom. Consequential choices include material commitments of resources, public release or data disclosure beyond standing authorization, and difficult-to-reverse changes. An explicitly selected mode can change resource usage; decision and approval requirements still apply. The optional `route` command uses these same rules and preserves the configured caps.

| Mode | Typical work | Default concurrent / total starts | Review |
|---|---|---|---|
| ECO | Localized, low-risk, known change | 0 / 0 | Direct verification |
| STANDARD | Normal development with multiple steps | 3 / 4 | Independent review for significant changes where supported |
| COMMAND | Cross-system work, substantial risk, independently owned workstreams | 4 / 8 | Architecture plan, independent QA and security review |

Use the stricter of project configuration, user-approved budget, available native slots, and host permissions. STANDARD has a hard ceiling of three concurrent subagents. Before dispatch, record the mode, concurrency and total-start caps, starts used (including failed starts and retries), estimated effort, outstanding slots, and any user budget. Planning and review agents count. If a user requires a hard cost, token or time cap the harness cannot enforce, do not dispatch under that cap. A project setting does not create a native tool or grant authorization.

Give each worker a task ID, outcome, acceptance checks, source pointers and revision, assigned paths, read/write scope, permissions, and expected report. The chair is depth 0 and the only dispatcher. Give workers no delegation tool where the host supports tool scoping. At depth 1 and above, `allowance --depth N` returns zero. Workers send evidence gaps or specialist requests back to the chair. The chair tracks task IDs, blocks self, duplicate, and circular requests, and reassigns only for a specific evidence gap or a justified retry within the budget. For boardroom work, allow at most one clarification round. Assign one writer per path and use separate worktrees when available and authorized. Hold integration until prerequisites have passed. Check diffs and evidence independently and record remaining risk.

Codex can use native subagents and its project or user agent configuration where supported. Claude Code can use its Agent tool and native subagents where enabled. These role briefs are portable instructions, not installed native agent profiles. Check available tools and native permission settings first. If unavailable, run the required roles as sequential passes and label the review as a self-review. Never fabricate agent activity.

| Role | Assignment and evidence |
|---|---|
| Chief of Staff | Own plan, dependencies, budget, integration, and user decisions |
| Chief Architect | Compare viable designs and record tradeoffs and decision |
| Backend Engineer | Verify API and persistence behavior, including migration and failure paths |
| Frontend Engineer | Verify interactions, layout, and accessibility at supported sizes |
| Research Specialist | Cite primary sources and identify gaps and dates |
| Security Engineer | Review trust boundaries, permissions, data handling, and dependency exposure |
| QA Engineer | Report reproducible commands and observed acceptance and regression results |
| DevOps Engineer | Verify release, environment, rollback, and deployment prerequisites |
| Knowledge Manager | Index durable evidence, decisions, preferences, and handoffs |
| Performance Engineer | Measure representative workloads and report baseline and change |
| Independent Reviewer | Review against acceptance criteria and report findings with severity and evidence |
| Independent Critic | Challenge boardroom assumptions, test conclusions against counterevidence, and identify failure modes or a cheaper test |
| Research Methods Specialist | Check experimental controls, statistical assumptions, and reproducibility criteria |
| Data Steward | Verify provenance, data quality, rights, and lifecycle constraints |
