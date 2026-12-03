# Attribution of the legislation sample

The files in `sample/` are copies of public legislation. Each file, its source URL, its licence, the date it was fetched and its sha256 are in [sample/manifest.yml](sample/manifest.yml). The code in this repository is not under these licences.

## United Kingdom

Contains public sector information licensed under the [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/).

Source: [legislation.gov.uk](https://www.legislation.gov.uk/), The National Archives. © Crown and database right.

- `sample/uk/ukpga-1978-30.xml`: Interpretation Act 1978 (c. 30), revised version, CLML XML.
- `sample/uk/ukpga-1978-30.effects-1.feed`: the first page of the list of changes to that Act.

Only UK Public General Acts (`ukpga`) are used. legislation.gov.uk reuses some content that is derived from EUR-Lex under other terms; the sample has none of it.

## Queensland

© The State of Queensland (Office of the Queensland Parliamentary Counsel). Licensed under a [Creative Commons Attribution 4.0 International licence (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/).

Source: [Queensland Legislation](https://www.legislation.qld.gov.au/), [copyright statement](https://www.legislation.qld.gov.au/copyright).

- `sample/qld/act-1992-026.xml`: Legislative Standards Act 1992, current in-force version, XML.

## Changes

The sample files are not changed. `pipeline/parse.py` reads them, and its output (acts, provisions, citations and amendments) is a derived work under the same licences, with this attribution.
