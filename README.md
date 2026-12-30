# Mistral_gh_worker

Worker-Projekt für Mistral-Workflows auf Mistral Cloud (verwaltete Deployments).
Geplant ist hier eine Suite kleiner Automatisierungen rund um GitHub – der erste
Workflow ist `github-digest` (siehe Pull Requests gegen `main`).

## Was ist das?

Dieses Repository enthält ein mit dem Mistral CLI gescaffoldetes
[Mistral-Apps](https://docs.mistral.ai/studio/apps/overview)-Projekt mit einer
Workflows-Capability. Der Python-Worker liegt unter `apps/worker` und wird von
Mistral Cloud als **verwaltetes Deployment** gebaut und betrieben – aus jeweils
einem gepushten Commit dieses Repositories.

## Projektstruktur

```
apps/worker/src/worker/workflows/   Workflow-Module (werden automatisch entdeckt)
apps/worker/src/worker/entrypoints/ Worker-Einstiegspunkt
apps/worker/tests/                  Tests des Workers
deploy/docker/Dockerfile.worker     Image für das verwaltete Deployment
mistral.json                        Deklaration der Module gegenüber der Plattform
```

## Entwicklung

Voraussetzungen: [Mistral CLI](https://docs.mistral.ai/studio/mistral-cli/quickstart),
`uv`, Bun, Python 3.12+.

```bash
bun run install-all   # Installiert Bun- und uv-Workspaces
mistral dev           # Startet die App lokal (braucht MISTRAL_API_KEY in .env)
bun run check         # Build + alle Checks
```

Vor dem Schreiben eines Workflows bitte `AGENTS.md` und
`.agents/skills/capability-workflows/SKILL.md` lesen – dort stehen die
Determinismus-Regeln, Pflicht-Checks und der Testlauf, die jeder Workflow
bestehen muss.

## Deployment

Verwaltete Deployments bauen aus einem gepushten Commit auf github.com,
geklont über die **Mistral GitHub App** (muss auf diesem Repository installiert
sein). Voraussetzung auf Organisationsseite: pay-as-you-go oder Enterprise.

```bash
mistral apps deploy   # deployed den gepushten Commit als <app>-<module>
```

Details: [Managed Deployments](https://docs.mistral.ai/studio/deployments/managed/workflows).

## Roadmap

1. **Phase 1** – `github-digest`: manueller Start mit Repo-Handle und Datum,
   Digest der gemergten und review-wartenden Pull Requests als Slack-Nachricht
   in die eigene Selbst-Konversation (on-behalf-of, mit den persönlichen
   Connector-Credentials des Startenden).
2. **Phase 2** – zeitgesteuerter Digest (Schedule) mit workspace-weiten
   Credentials.
3. **Phase 3** – Trigger auf PR-Events und Fehlerbenachrichtigung.
