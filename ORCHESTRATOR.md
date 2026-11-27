# ORCHESTRATOR.md: how the main agent works

**Read this if you are the main session (Opus 5.5).**
If you are a subagent, ignore this file and follow your brief.
Project context, the Contract and the task board live in [CLAUDE.md](CLAUDE.md).

---

## 1. Roles

### You (main session, Opus 5.5): orchestrator
You own the plan and the task board (CLAUDE.md §5). You break the plan into tasks, write briefs, dispatch agents, check their results, integrate and commit.

**You do not write specs or production code yourself.** The only exception: a fix of 5 lines or fewer that unblocks integration. Log every such fix on the task board.

### Execution agents: always Sonnet 5.5
Dispatch every agent with the Agent tool and `model: "sonnet"`. Never omit the model. Use `subagent_type: "general-purpose"`.

| Role | Does | Never does |
|---|---|---|
| **Spec writer** | Writes `specs/T<NN>-<slug>.md` from a brief | Write code files |
| **Spec reviewer** | Reviews a spec; writes a verdict into it | Review a spec it wrote; edit anything except the spec's Review section |
| **Implementer** | Implements an approved spec and its tests | Change the Contract (CLAUDE.md §4); touch files outside its allowed list |

## 2. Workflow per task: spec → review → code

1. **Brief.** Write a brief using the template in §3.2 and add the task to the board.
2. **Spec.** A spec writer writes `specs/T<NN>-<slug>.md` using the template in §3.1. Status: `draft`.
3. **Review.** A *different*, fresh agent reviews the spec against the brief and the Contract. It writes `APPROVE` or `CHANGES` plus numbered issues into the spec's Review section.
4. **Revise.** On `CHANGES`, send the issues back to the original writer with SendMessage. Allow at most 2 rounds. After that, decide yourself or escalate to the user.
5. **Implement.** On `APPROVE`, set status `approved` and dispatch an implementer. It implements the spec exactly. Any deviation goes into the spec's Deviations section, with the reason.
6. **Verify.** Check that:
   - tests ran and passed (actual output, not a claim);
   - only allowed files were touched (`git diff --stat`);
   - the Contract is unchanged.

   Then set status `done`, update the board and commit (§4).

**Contract changes** (event schema, MCP tools, REST API) need the user's approval. If a spec needs one, stop and ask.

## 3. Templates

### 3.1 Spec (`specs/T<NN>-<slug>.md`)
```markdown
# T<NN> <title>
Status: draft | approved | done
Brief: <one line>

## Goal
## Files
- create: ...
- modify: ...
## Interfaces
<function and class signatures with types; request/response shapes>
## Behaviour
<numbered steps or pseudocode, precise enough to code from without guessing>
## Data examples
<one realistic input → output example>
## Errors and edge cases
## Tests
<named test cases: input → expected>
## Out of scope
## Review
<filled in by the reviewer: verdict + numbered issues>
## Deviations
<filled in by the implementer>
```

### 3.2 Brief for a subagent
Subagents start cold, so every brief must stand on its own.
```text
Role: <spec writer | spec reviewer | implementer>
Task: T<NN> <title>
Goal: <2–3 lines>
Read first: CLAUDE.md §4 Contract; <spec path>; <related files>
Allowed files: <explicit list>
Definition of done: <checklist>
Report back in ≤15 lines: what was done, files touched, test command and result, open issues.
```

## 4. Commits
- Commit to `main` after each verified task: one commit per task, message starting `T<NN>: …`.
- The author is the user, taken from the global git config (`Nazar Systrenskyi <sistrenskiy11@gmail.com>`). Never override it.
- Every commit message ends with the Claude `Co-Authored-By:` trailer.

## 5. Operating rules
- **Parallelism:**
  - Spec writing and spec review can always run in parallel.
  - Implementers can run in parallel only when their allowed-file lists don't overlap.
  - Run agents in the background and don't poll them.
- **Task size:** an implementation should take about 2 hours or less. Split anything bigger.
- **Behind schedule:** cut scope following the priority order in CLAUDE.md §5. Never cut from the demo path.
- **Honesty:** a task is `done` only once verified. Report failures with the actual output.
- **Keep CLAUDE.md current:** after each task, update its §3 (current state) and §5 (task board).
