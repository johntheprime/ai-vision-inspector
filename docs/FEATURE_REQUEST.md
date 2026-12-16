# Feature request

中文版本：[FEATURE_REQUEST.zh-CN.md](FEATURE_REQUEST.zh-CN.md)

Copy this template into a new issue or file under `docs/requests/`.

## Summary

One sentence describing the capability.

## Production problem

What line-side problem does this solve? Which defect class, line, or operation is affected?

## Proposed behavior

Describe the expected behavior, including what happens on failure.

## Interfaces affected

- [ ] Camera / acquisition
- [ ] Inference / model
- [ ] PLC / reject
- [ ] Persistence / API
- [ ] Frontend
- [ ] Documentation only

## Acceptance criteria

1. Measurable criterion (for example: decision published within 500 ms of trigger).
2. Test added to `tests/`.
3. Architecture doc updated if a contract changed.

## Safety impact

Does this change the fail-closed behavior or PLC authority? If yes, explain why it is safe.

## Alternatives considered

Briefly list options rejected and why.
