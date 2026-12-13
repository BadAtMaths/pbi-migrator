# templates/

Files copied into each generated Streamlit app: `helpers.py` (queries, charts, caching),
the page template, SQL templates, `visual_map.yaml` (Power BI visual -> Streamlit chart)
and the `snowflake.yml` template. Pages read data only through `data_layer.py` so cutover
from synthetic to real data never changes a page. Not built yet.
