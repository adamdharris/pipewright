select uri, act_uri, jurisdiction, number, heading, text_sha256
from {{ ref('src_legislation__provisions') }}
