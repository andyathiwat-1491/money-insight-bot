# Project instructions

## Coding conventions

- Use Python with four-space indentation, descriptive names, and type hints at module boundaries.
- Keep Discord and Streamlit code focused on their interfaces. Put reusable transaction, OCR, categorization, and reporting logic in `services/`.
- Use `Decimal` or integer minor units for money. Store currency explicitly and use timezone-aware timestamps. Use Asia/Bangkok for report dates and the 23:59 schedule.
- Keep tests under `tests/` and use synthetic receipts and transactions. Cover parsing failures, duplicate submissions, and day boundaries when implementing those behaviors.
- Generate charts and suggestions from recorded transactions. Cite the spending figure or observed pattern behind the single daily suggestion.

## Security and privacy

- Read secrets from environment variables or a secret store. Keep real values out of source control, logs, fixtures, and workflow exports. Use placeholders in `.env.example`.
- Treat receipt images, transaction text, OCR output, and reports as private financial data. Store them in access-controlled locations, keep them out of Git, and limit retention of raw receipts.
- Minimize collected data and omit account balances. Avoid logging raw messages, receipt contents, account identifiers, credentials, or connection strings.
- Validate attachment type and size before processing. Treat extracted text as untrusted input and use parameterized database operations.
- Use least-privilege credentials and scope transactions and reports to their owner. Keep privileged Supabase credentials on the server.
- Keep receipt OCR and optional AI processing local unless the project owner explicitly authorizes an external processor for financial data.
