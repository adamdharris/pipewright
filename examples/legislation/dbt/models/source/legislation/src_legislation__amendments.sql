{{ config(pre_hook="{{ load_raw('amendments') }}") }}

select * from {{ source('legislation', 'amendments') }}
