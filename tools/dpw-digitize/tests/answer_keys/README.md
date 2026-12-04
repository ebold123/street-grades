# Answer keys

One CSV per sheet (`011.csv`, `090.csv`), started from `dpw-digitize answer-key NNN`
(or the `answer_key.csv` in a workflow run's artifacts) with `correct_value` filled in:

- a number: the value printed on the sheet
- `ok`: `value_read` is right
- `missing`: there is no such value on the sheet (a false detection)
- blank: not checked yet; the row is ignored

Rows are matched to later runs by CNN node, or CNN segment and station, so a key keeps
working when detection changes. `dpw-digitize score` and the publish job report
accepted-correct, accepted-wrong, unresolved and not-found counts against these keys,
and `tests/test_answer_keys.py` fails if a wrong value is accepted.
