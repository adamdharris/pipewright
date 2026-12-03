# Database Modernisation plugin

The terms of the plugin itself. The terms of a system that a run modernises go in the glossary of that run, `.modernise/analysis/<system>/GLOSSARY.md`.

## Language

**Run**:
The artefacts of one modernisation of one system: SCOPE.yml and the files that the steps write to its folder. A Run is read as one unit.
_Avoid_: analysis, workspace (a workspace can hold many runs)

**Run folder**:
The folder of one run, `.modernise/analysis/<system>/`. Each run file has a name in the run (for example `model.json`), and `LAYOUT` in `pipewright/core.py` gives its subfolder. Scripts, the recorded input hashes and the messages use the name, and `Workspace.file` gives the path. A file can move to another subfolder, and no step turns stale.
_Avoid_: analysis folder, output folder

**Valid run**:
A run where ASSESS succeeded, the claims and the plan pass validation, the target has no errors, and each evidence record is accounted for.
_Avoid_: complete run, good run

**Current-state model**:
The entities and relations that ASSESS builds from the evidence of a run. Each relation cites its evidence and has a confidence: observed, resolved or inferred.
_Avoid_: model (alone, when the target could be meant), lineage (the lineage is the part of the model in the pipeline)

**Lineage view**:
The MAP view of the current-state model: the data objects and operations of the pipeline, each with its layer and group, and the data flow between them. MAP sets the layer and the group; readers only read them.
_Avoid_: topology (the file name, not a concept), map (the HTML page that draws the view)

**Coverage**:
The status of each relevant evidence record after ASSESS: *used* (the model cites it), *context* (kept for checks and claims), *unresolved*, *excluded* or *unaccounted* (no rule handled it). A valid run has no unaccounted record.
_Avoid_: ledger (alone), accounted for (say the status)

**Step**:
One stage of a run, with its own outputs: ASSESS, MAP, PLAN or REPORT. A step ran when all of its outputs exist.
_Avoid_: stage, phase (a phase is a group of plan items)

**Check**:
A test of the current-state model for one condition. It *fired* when it found the condition. A fired check is the basis of a finding.
_Avoid_: rule (a policy rule is a different thing), probe (a probe tests the plan, not the current state)

**Claim**:
A statement that ASSESS makes about the system, with the evidence that supports it: a *finding* (a check fired), an *assumption* (a relation that rests on a name match only) or an *unknown* (evidence that is missing). A claim never changes kind: ASSESS does not turn an assumption or an unknown into a finding.
_Avoid_: result, issue

**Stale step**:
A step whose inputs changed after it ran, so that its outputs can disagree with the steps before it. A stale PLAN is still a valid run: the report shows the plan numbers with a warning, and names the command to run. The hashes read CRLF line ends as LF, so a git checkout that changes only the line ends does not make a step stale.
_Avoid_: out of date, invalid (a stale run can be valid; see Valid run)

**Fired finding**:
A FINDING claim with at least one linked check that fired.
_Avoid_: open finding, triggered finding

**Addresses**:
A plan item addresses a finding when the item states the finding as its reason, and the finding fired when PLAN ran. An item that only cites a fired finding *touches* it.
_Avoid_: fixes, resolves, covers

**Target component**:
A part of the target state that TARGET.yml names, with its flows to other components and the files that make it. The target view draws one box for each. Its status comes from its target items.
_Avoid_: node (a node is any box on the map), module

**Target view**:
The MAP view of the target state: the target components, their target operations and target infrastructure objects, the stated flows between them, and where the current objects move. A Show choice can hide dbt or Terraform objects without breaking the flows between their target components.
_Avoid_: target topology (the file name, not a concept), target layout (a Map layout places the view)

**Plan item**:
The work that PLAN derives from one item of TARGET.yml: the difference between its current entities and its target text. PLAN invents no work, and the method is for a person to write.
_Avoid_: task, work item, ticket

**Phase**:
A group of plan items that share one place in the order of work. The area of an item sets its phase, unless the item sets another.
_Avoid_: stage, step (a step is a stage of a run)

**Frontier**:
The open questions about the lowest phase that is not yet decided, in rounds of four, that grill-me puts to people next. Each question is a *decision*, a *fact* or an *agreement*.
_Avoid_: backlog, question list

**Readiness**:
The state of a plan item when PLAN ran: *ready* (nothing stops it), *needs agreement* (its target is proposed in a source document, and the team has not agreed it) or *blocked* (see Blocked item). PLAN sets it; readers only read it.
_Avoid_: status (that word is for the state of a step or of a check)

**Blocked item**:
A plan item with at least one decision, conflict or unknown that stops it. Its Readiness is *blocked*. The first blocked phase is the lowest phase with a blocked item.
_Avoid_: stuck item, open item

**Database session**:
The access of a run to one database connection of SCOPE.yml. Its role is checked before it sends anything, it sends only read-only statements, and it logs each statement. An offline session replays a saved inventory, its context too, and its role is not checked.
_Avoid_: adapter (an adapter is how a session reaches the database), connection (that is the name in the Snowflake connections file)

**Trace**:
One real object followed through the pipeline: the tables that hold its rows, the route from its source file to the layer that the trace names, the checks of its test, and the runs of that test. SCOPE.yml lists the traces of a run.
_Avoid_: path (a path of the map is any route between nodes), sample

**Landing path**:
The path of a file in landing, relative to the landing prefix.
_Avoid_: stage path (that is the path in a Snowflake stage)

**Route of a landing path**:
The raw table or tables that a landing path reaches, or unrouted when no pattern matches it.
_Avoid_: file mapping, destination

**Stop layer**:
The target layer where a dry run stops. The default is transform.
_Avoid_: cutoff, target layer (target layer is the layer of an object)

**Run index**:
The list of all runs on a computer, so that a command can find a run by its system name.
_Avoid_: run list, registry

**Target operation**:
A dbt model that a target component names in its `files:`, drawn in the target view as "build <model>" with the model that it builds. MAP reads it from the file, without ASSESS. It is *proposed* until ASSESS finds the same model in the same repository; then it is *built*.
_Avoid_: target model (alone: the model is the output of the operation), planned operation

**Target infrastructure object**:
A Snowflake object that a Terraform file (`.tf`) in the `files:` of a target component makes: a database, schema, stage, file format, integration, task or user. MAP reads it with python-hcl2, without ASSESS and without terraform. It is *proposed* until ASSESS finds an object of the same type and full name; then it is *built*. A grant is not a box: the inspect panel of the object shows it. Roles and warehouses are shown on the objects that name them.
_Avoid_: resource (a Terraform resource can be a grant or give many objects), infra node

**Pipeline map page**:
The HTML page of a run, `html/pipeline-map.html`, that draws the lineage view and the target view. Its data comes from one Run through `map_page.page`; `render_topology_html.py` only turns the data into HTML and writes it.
_Avoid_: topology page (the old file name), map (alone: the map is what the page draws)

**Map layout**:
How the pipeline map places the nodes of a view: *Layers* (one column for each layer, the default), *DAG* (a layered dependency graph, each box after the boxes that it reads) or *Overview* (one box for each group or target component). A layout changes the places, not the nodes or the relations that MAP found. `pipewright/layout.py` (`layout(view)`) gives the three layouts of a view.
_Avoid_: view (the current view and the target view are views; each one has the three layouts), mode

**Merged box**:
In the DAG layout, one box for an operation and the one object that it writes, when no other operation writes that object. It has the name of the object, and its inspect panel shows both.
_Avoid_: combined node, step

**Critic finding**:
A gap that the plan critic identified through a review lens, with what, where, why it matters, and a concrete change.
_Avoid_: critic issue, plan defect

**Lens**:
A perspective through which the plan critic reviews a plan, such as reconciliation, replay, or cut-over.
_Avoid_: review angle, check category

**Probe**:
A deterministic check that tests the plan and target artefacts for one review lens.
_Avoid_: heuristic, detector

**Refuter**:
A skeptical reviewer agent that searches for evidence to disprove a serious critic finding.
_Avoid_: counter-critic, judge

**Split finding**:
A critic finding where the finder and the refuter disagree, left for a human to decide.
_Avoid_: disputed finding, tied finding

**Policy rule**:
One rule of a source that the debate argues from: a convention of a team paper, a practice or a vendor practice (the `kind` of the source), with a stable ID that starts with the source key (for example `V-DBT-1`), the section that states it and the target areas that it applies to. `policy/*.yml` holds them. A rule of a draft paper supports a proposal only.
_Avoid_: guideline, standard (a rule is not agreed until its file says `status: agreed`)

**Content pack**:
A folder with the layout of the plugin root (`policy/`, `checks/`, `plan/`, `preflight/`) that a run lays over the plugin's own content. An organisation keeps its own policy sources, checks and questions in a pack. `PIPEWRIGHT_PACKS` and `packs:` in SCOPE.yml name the packs, and `run.json` records each one with its hash. A pack item replaces the plugin item with the same ID. A pack can make the autonomy stricter, never weaker.
_Avoid_: overlay, plugin extension, config

**Debate**:
The autonomous form of grill-me. For each frontier item, two advocate agents argue opposite answers with citations, a script checks every citation, and two judge runs pick a winner. A tie rule decides a close case. The answers go to one pull request. The debate proposes; it never decides.
_Avoid_: vote, auto-decide

**Autonomy action**:
What the debate may do with the answer of an item: *close* (a fact that the agent cited), *propose* (the approval of the pull request decides) or *escalate* (a person decides; the agent gives the options and a recommendation). `policy/autonomy.yml` sets it, and SCOPE.yml can only make it stricter.
_Avoid_: permission, trust level

**Ratify**:
The step that makes the proposals of a debate decided after the accountable reviewer approves its pull request. It names the approver and the pull request in the review log, the decision record and TARGET.yml.
_Avoid_: approve (a person approves; ratify records the approval), merge

**Conformance check**:
A check of the target repository against a policy rule, from its files only, with no database: for example the folder and name of each model, CODEOWNERS, or a test plan in the pull request template. `checks/repo_catalogue.yml` lists them, and `check_repo.py` writes `CONFORMANCE.md`.
_Avoid_: lint (a conformance check tests a team rule, not code style), assessment check (that one reads the current-state model)

**Review candidate**:
A change to the code of a target repository that an architecture review proposes, for example to give a rule one owner or to make a module deeper. It has an ID (`R-NNN`) and a status: proposed, provisional (the agent answered for the person), decided, built (with its Bolt) or rejected. `reviews/candidates.json` in the run holds them, and `review_log.py` writes it. The next review does not raise a decided, built or rejected candidate again.
_Avoid_: recommendation, suggestion, critic finding (that one is a gap in the plan, not in the code)
