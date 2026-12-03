{{ config(pre_hook="{{ load_raw('acts') }}") }}

select * from {{ source('legislation', 'acts') }}
