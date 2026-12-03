# Images

The screenshots in the README come from the public legislation case study (`examples/legislation`) only. Never take one from a run on a real system: a report shows the names of its tables, buckets and repositories.

To make them again:

```bash
python examples/legislation/workspace.py ../legislation-workspace
python scripts/modernise.py legislation --workspace ../legislation-workspace
```

Then take each page with headless Chrome, at twice the pixel density so that the text stays sharp:

```bash
chrome --headless=new --window-size=1400,860 --force-device-scale-factor=2 --hide-scrollbars --virtual-time-budget=15000 --screenshot=docs/images/report.png file:///<workspace>/.modernise/analysis/legislation/html/index.html
chrome --headless=new --window-size=1400,640 --force-device-scale-factor=2 --hide-scrollbars --virtual-time-budget=15000 --screenshot=docs/images/pipeline-map.png file:///<workspace>/.modernise/analysis/legislation/html/pipeline-map.html
```
