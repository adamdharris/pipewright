select uri, jurisdiction, title, cast(year as integer) as year, number, in_sample
from {{ ref('src_legislation__acts') }}
