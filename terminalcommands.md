# Terminal Commands

Open two terminals and paste one command in each.

## Back end (Terminal 1)

```bash
cd /home/susil/Projects/supply_chain_analysis_automation && PYTHONPATH=src .venv/bin/python -m supply_chain_analytics.ingestion.folder_watcher
```

## Front end (Terminal 2)

```bash
cd /home/susil/Projects/supply_chain_analysis_automation && PYTHONPATH=src .venv/bin/python -m streamlit run src/supply_chain_analytics/dashboard/app.py
```

## Open in browser

http://localhost:8501

## Stop

Press `Ctrl+C` in each terminal.

If you see "port already in use", an old copy is still running: stop it with `Ctrl+C` in its terminal, then run the command again.
