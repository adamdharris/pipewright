{{ config(pre_hook="{{ load_raw('provisions') }}") }}

select * from {{ source('legislation', 'provisions') }}
