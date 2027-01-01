# AuditDesk

Web app **locale** (Linux, mono-utilisateur) pour créer, lire, éditer et
réexporter des rapports d'audit **IFS Food v8 (.ifs auditXpress)** et
**BRCGS Food Safety Issue 9 (.docx F908)**, dans des fichiers qui restent
ouvrables sous Windows (auditXpress / Word).

L'auditeur choisit au démarrage : **IFS seul, BRCGS seul, ou audit combiné**.

## Démarrage rapide

```bash
python3 app.py        # http://127.0.0.1:8765
```

Aucune dépendance pip : bibliothèque standard Python + `lxml`.
`PORT` permet de changer le port. Tout est local : aucun envoi réseau.


## Déploiement à partir du repo

### 1. Sur ta machine Linux (usage local, le plus simple)

```bash
git clone https://github.com/Visitune/auditdesk.git
cd auditdesk
python3 -m pip install lxml   # seule dépendance (souvent déjà installé)
python3 app.py                # http://127.0.0.1:8765
```

### 2. Docker (serveur, VPS, autre machine)

```bash
git clone https://github.com/Visitune/auditdesk.git
cd auditdesk
docker compose up -d --build
# http://127.0.0.1:8765
```

Les brouillons (`sessions/`) et exports (`exports/`) sont montés en volumes :
ils survivent aux rebuilds. Mettre à jour : `git pull && docker compose up -d --build`.

### 3. Service systemd (alternative sans Docker)

```bash
sudo useradd --system auditdesk 2>/dev/null || true
sudo cp -r auditdesk /opt/auditdesk && sudo chown -R auditdesk /opt/auditdesk
sudo tee /etc/systemd/system/auditdesk.service > /dev/null << 'UNIT'
[Unit]
Description=AuditDesk
After=network.target
[Service]
User=auditdesk
WorkingDirectory=/opt/auditdesk
Environment=HOST=127.0.0.1 PORT=8765
ExecStart=/usr/bin/python3 app.py
Restart=on-failure
[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload && sudo systemctl enable --now auditdesk
```

### Sécurité — important

L'application n'a **aucune authentification** (conçue mono-utilisateur local).
Ne l'expose jamais directement sur Internet. Par défaut elle n'écoute que
`127.0.0.1` (et le compose Docker publie le port sur localhost uniquement).
Pour un accès distant : VPN (ex. Tailscale/WireGuard) ou reverse proxy avec
mot de passe (nginx `auth_basic`, Authelia…) devant le service.

## Fonctionnalités

### IFS Food v8

- **Création de zéro** : rapport vierge (232 exigences), ou rapport entier
  **noté A** avec phrases types FR/EN sur les exigences à résumé pré-complété.
- **Import** d'un `.ifs` existant (glisser-déposer, sélecteur, ou fichiers du
  dossier courant) et **démarrage d'une nouvelle année** depuis le N-1
  (NC vidées de leur note et reportées « à revérifier », obligatoires/KO à
  mettre à jour, NA reconduits à confirmer, le reste stable en A).
- Écran en 3 zones : navigation chapitres/exigences (couleurs de priorité :
  rouge = à corriger, orange = à compléter, bleu = NA, vert = fait),
  texte de l'exigence + aides du guide au centre, notes/score à droite.
- Texte officiel FR des 232 exigences et onglets d'aide (bonnes pratiques,
  questions d'exemple, éléments à vérifier, exemples de NC).
- Score IFS et % calculés en direct ; validation FT-IFS-07/08 en continu
  (résumés FR/EN obligatoires, champs spécifiques, NA interdits).
- À chaque export : cohérence recalculée (compteurs, %, `matrixResult`) et
  **régénération des 3 hashes d'intégrité** — le fichier rouvre dans auditXpress.

### BRCGS F908

- **Création de zéro** depuis le modèle officiel vierge, ou import d'un `.docx`.
- Édition des champs balisés du modèle (content controls) **sans casser les
  balises Word** : seuls les textes des `<w:sdt>` sont modifiés en place.

### Confort d'usage

- Plein écran, menu de gauche repliable (/dépliable), chapitres en accordéon.
- **Sauvegarde automatique** : chaque modification est persistée sur disque
  (`sessions/`, ignoré par git) ; la session est restaurée après rechargement
  de la page ou redémarrage du serveur. La fiche en cours de frappe est
  auto-enregistrée.
- Exports horodatés dans `exports/` ; l'original n'est jamais écrasé.
- Assistant IA **préparé mais inactif** : écran de réglages (Gemini/Groq,
  clé en `localStorage`, jamais dans le code), aucun envoi dans ce prototype.

## Architecture

| Fichier | Rôle |
|---|---|
| `app.py` | Serveur local (stdlib) + API JSON + persistance des sessions |
| `static/index.html` | Interface complète (HTML/CSS/JS vanilla, sans build) |
| `engine/ifs_rehash.py` | Hashes d'intégrité `.ifs` (object-hash SHA-1) |
| `engine/ifs_edit.py` | Édition/cohérence IFS, mapping UUID→n°, règles FT-IFS-07/08 |
| `engine/ifs_scaffold.py` | Construction d'un rapport IFS vierge |
| `engine/brc_docx.py` | Inventaire/édition tag-safe des `<w:sdt>` du F908 |
| `engine/ifs_v8_requirements.json` | Liste canonique des 232 exigences (n°, chapitre) |
| `engine/ifs_official_structure.json` | UUID canoniques + drapeaux KO/résumé-type du module |
| `engine/ifs_official_texts_fr.json` | Textes FR + onglets d'aide des 232 exigences |
| `engine/ifs_requirement_texts.json` | Résumés de repli (skill `expert-ifs`) |
| `assets/F908_template_vierge.docx` | Modèle BRCGS F908 vierge officiel |

## Confidentialité

Aucune donnée de rapport réel n'est dans le code ni dans le repo :
les `.ifs`/`.docx` clients, `exports/` et `sessions/` sont ignorés par git.
Les données sensibles ne sont lues qu'au runtime, depuis le dossier de
travail de l'auditeur. Les textes de référence proviennent des repos
`Visitune/myskills` et `Visitune/ifs-assistant` (voir remerciements).

## Limites du prototype

- Narration des clauses BRCGS (Section 3) non éditable pour l'instant ;
  seuls les champs balisés du modèle sont éditables.
- Les `fieldAnswers` IFS complexes hors champs obligatoires connus sont
  affichés en lecture seule.
- Le rapport IFS vierge généré doit être validé à l'ouverture dans
  auditXpress (les modules serveur d'auditXpress peuvent demander des
  compléments d'identité/de scope à la première ouverture).

## Remerciements

Moteur IFS, textes et templates repris des repos de l'auteur :
`Visitune/myskills` (skills `ifs-report-editor`, `prerapport-ifs`,
`brcgs-f908-report-generator`, `expert-ifs`) et
`Visitune/ifs-assistant` (`ifs_food_v8_fr.json`).

## Licence

MIT — voir `LICENSE`.
