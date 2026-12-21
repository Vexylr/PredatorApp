# PredatorApp

Tray app and local hunt server for the [Predator](https://github.com/Vexylr/Predator) addon.

The addon paints a strip on the WoW window. This app reads that strip, matches hunts, and writes the result back.

1. Install Python 3.12.
2. `pip install -r requirements.txt`
3. Copy `config.example.json` to `config.json`.
4. Set `wowRoot` to your WoW folder, and `combatLog` to that folder's `Logs/WoWCombatLog.txt`.
5. Run `start-predator.bat`.

`config.json` stays on your machine. Scores, the inbox, and logs stay there too.

WoW has to be in a visible window. The Hunt tab should show App Ok and Server Ok before you queue.
