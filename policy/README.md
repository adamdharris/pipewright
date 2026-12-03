# Policy: the rules that the debate argues from

For: the people who keep the team conventions, and the agents of the `debate` skill.

Each YAML file holds the rules of one source. Its `kind` says what the source is: `team_paper` (a paper of the team, for example an options paper), `practice` (a digest of ways of working) or `vendor` (vendor best practice). The kind sets the rank of the rules in `autonomy.yml`. The plugin ships only `vendor.yml`. A team's own papers and practices come from a content pack (see `GLOSSARY.md`). A rule has:

| Key | Meaning |
|---|---|
| `id` | A stable ID that starts with the `source` key of the file, for example `V-DBT-1` in the source `V`. A debate case, a check and a decision record cite it. |
| `anchor` | The heading of the section that states the rule, as a GitHub anchor. `sync_policy.py` hashes that section. |
| `text` | The rule in one or two sentences. Do not copy the rationale of the paper. Cite the paper. |
| `areas` | The `area` values of `TARGET.yml` items that the rule applies to. |
| `checks` | Optional. The checks in `checks/repo_catalogue.yml` or `checks/catalogue.yml` that test the rule. |
| `defers_to` | Optional. Another source decides this point, for example a pipeline code paper defers schema names to a layout decision paper. |

The file has `source` (capitals and digits, for example `V`), `kind`, `doc` and `status`. `doc` uses the same `<repository>:<path>` form as the `sources` of `TARGET.yml`, so that the debate can join a policy file to a target item. A vendor rule has a `url` instead of an anchor. `status` is `draft`, `agreed` or `superseded`. When the team agrees a paper, change `status` here. A draft rule supports `proposed` answers only.

`autonomy.yml` holds the rank of each kind of source, the tie rule and what an agent may close. A run can make it stricter in `SCOPE.yml` (`autonomy:`). It cannot make it weaker.

Run `scripts/sync_policy.py <system> --workspace <dir> check` to see which rules changed in their source after the last debate.
