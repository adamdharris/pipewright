{{ config(pre_hook="{{ load_raw('citations') }}") }}

select * from {{ source('legislation', 'citations') }}
