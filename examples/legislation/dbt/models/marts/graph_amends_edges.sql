-- One edge from the amending act to what it changed: the provision of the sample that holds the change, else the act.
select
    id,
    jurisdiction,
    type,
    affecting_act_uri,
    affecting_uri,
    coalesce(affected_provision_uri, affected_act_uri) as target_uri,
    affected_provision_uri is not null as target_is_provision,
    affected_uri,
    applied,
    in_force_date
from {{ ref('src_legislation__amendments') }}
