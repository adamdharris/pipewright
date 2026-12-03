select from_uri, to_uri, to_act_uri, via
from {{ ref('src_legislation__citations') }}
