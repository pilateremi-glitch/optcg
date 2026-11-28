# Restock Watcher TCG (Pokémon & One Piece, FR/BE/LU)

Ce programme envoie une alerte Telegram dès qu'un produit scellé repasse en stock au prix retail, ou jusqu'à 15 % au-dessus.

## Installation (10 min)

1. **Bot Telegram** : sur Telegram, écris à **@BotFather**, tape `/newbot` et récupère le **token**.
   Envoie ensuite un message à ton bot, puis ouvre `https://api.telegram.org/bot<TOKEN>/getUpdates` dans un navigateur. Tu y trouves le nombre `"chat":{"id": ...}` : c'est ton **chat_id**.
2. **GitHub** : crée un dépôt **public** (les minutes Actions sont illimitées, alors qu'en privé tu serais vite à court). Envoie-y tous les fichiers, y compris le dossier `.github`.
3. Dans le dépôt, va dans **Settings → Secrets and variables → Actions → New secret** :
   - `TELEGRAM_TOKEN` : ton token
   - `TELEGRAM_CHAT_ID` : ton chat_id (plusieurs possibles, séparés par des virgules)
   Les secrets restent invisibles, même si le dépôt est public.
4. Va dans l'onglet **Actions**, active les workflows, ouvre « Restock Pokémon & One Piece » et clique sur **Run workflow**.
   Tu reçois alors « ✅ Surveillance démarrée ».

## Réglages (`config.yaml`)
- `tolerance_pourcent` : marge acceptée au-dessus du retail.
- `prix_ref` : prix retail estimé par type de produit, à ajuster selon le marché.
- `boutiques` : ajoute une ligne par boutique. Avec `type: auto`, les boutiques Shopify et WooCommerce sont détectées seules.

## À savoir
- Chaque lancement vérifie les boutiques **toutes les ~60 s pendant 4 min 30**. GitHub relance ensuite le programme toutes les ~5 min, avec parfois du retard.
- Les grandes enseignes (Fnac, Amazon…) bloquent souvent les robots. Dans ce cas, elles sont marquées « bloqué » dans les logs et ignorées.
- GitHub met en pause les tâches planifiées après 60 jours sans activité sur le dépôt. Fais un petit commit de temps en temps pour l'éviter.
- Pour tourner sur un PC ou un VPS (plus rapide) : `pip install -r requirements.txt`, puis
  `TELEGRAM_TOKEN=... TELEGRAM_CHAT_ID=... python monitor.py --duree 999999999 --intervalle 30`
