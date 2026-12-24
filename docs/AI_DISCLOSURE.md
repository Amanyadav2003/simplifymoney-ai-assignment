# AI Disclosure

This project used AI-assisted development tools, while the final implementation
and financial behavior remained subject to human review.

## AI tools used

- **GitHub Copilot via the Copilot SDK in VS Code** was available as a
  development assistant and was used to inspect the project and draft this
  disclosure. No project history establishes whether this tool generated or
  corrected application code in earlier development sessions.
- **Groq** is integrated into the application as an optional runtime intent
  classifier. It is not documented as a development-tool source or evidence
  of AI-authored code.

No other AI service or development assistant is verifiably identified by the
repository or available development context.

## Assistance

In the available development context, AI assistance was used or could assist
with:

- repository and documentation inspection;
- summarizing existing architecture and implementation decisions;
- drafting documentation and test descriptions;
- suggesting code, debugging approaches, or test cases, subject to review.

The project itself uses deterministic Python services for purchases, SIP
lifecycle changes, scheduling, and monetary calculations. Groq is limited to
chat intent classification and field extraction; it does not directly execute
transactions.

The repository does not provide a verifiable history that attributes individual
code, test, or architecture decisions to AI. Statements above should therefore
not be read as claims that AI already generated those project parts.

## Manual review and testing

The human developer remains responsible for checking the final code and
behavior. The existing evidence shows:

- pytest coverage is provided for money handling, purchases, SIPs, chat,
  API behavior, database models, gold pricing, and security-sensitive logging;
- the technical decision log documents design choices and trade-offs;
- the developer can run `python -m pytest` and Docker-related setup from the
  repository instructions.

Before submission, the developer should manually review generated suggestions,
run the test suite, verify API behavior, and confirm that the implementation
matches the assignment requirements.

## Responsibility

The human developer is responsible for:

- financial calculations, rounding, currency precision, and gold quantities;
- purchase and SIP transaction logic and confirmations;
- database constraints, idempotency, ownership checks, and authentication or
  authorization limitations;
- secret handling and security decisions;
- deployment and operational decisions;
- the final correctness and acceptance of the submitted project.

The application is simulated and does not move real money or gold.

## Concrete AI suggestion or output example

No specific incorrect AI suggestion or correction was recorded during development,
so the developer cannot provide a verified example.
