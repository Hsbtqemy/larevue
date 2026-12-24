# Déploiement Edito — VPS Ubuntu 24.04

Déployé sur VPS Infomaniak (Ubuntu 24.04 LTS, 2 vCPU, 4 Go RAM).
Chemins effectifs : `/home/edito/edito/`, venv dans `venv/` (pas `.venv`).

## Prérequis serveur

- Ubuntu 24.04 LTS
- Python 3.12+ (3.12.3 fourni par Ubuntu 24.04)
- Node.js 20 LTS+ (via NodeSource — apt fournit une version trop ancienne)
- PostgreSQL 16+
- nginx
- certbot (Let's Encrypt) — pour HTTPS, après l'ajout d'un domaine
- Dépendances système WeasyPrint : `libpango-1.0-0 libpangoft2-1.0-0`

```bash
sudo apt update && sudo apt upgrade -y

# Stack de base
sudo apt install -y python3-pip python3-venv python3-dev build-essential \
    libpq-dev git postgresql postgresql-contrib nginx \
    libpango-1.0-0 libpangoft2-1.0-0 fail2ban unattended-upgrades

# Node.js 20 LTS via NodeSource
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt install -y nodejs
```

## Firewall

UFW + firewall réseau Infomaniak (deux couches indépendantes) :

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow OpenSSH
sudo ufw allow 'Nginx Full'
sudo ufw enable
```

**Important** : ouvrir aussi les ports 22 et 80 (puis 443) dans le firewall
réseau Infomaniak (Manager → VPS → Régler le Firewall). UFW seul ne suffit pas.

## Utilisateur dédié

```bash
sudo adduser --disabled-password --gecos "" edito
sudo usermod -aG www-data edito

# Donner accès à nginx au répertoire home (traverse le socket), et à personne d'autre
sudo chgrp www-data /home/edito
sudo chmod 750 /home/edito
```

## Base de données

```bash
# Générer un mot de passe fort
openssl rand -base64 32

# Créer la base et l'utilisateur (commandes séparées pour éviter le bug \c)
sudo -u postgres psql -c "CREATE DATABASE edito_prod;"
sudo -u postgres psql -c "CREATE USER edito_user WITH PASSWORD 'MOT_DE_PASSE';"
sudo -u postgres psql -c "GRANT ALL PRIVILEGES ON DATABASE edito_prod TO edito_user;"
sudo -u postgres psql -c "ALTER DATABASE edito_prod OWNER TO edito_user;"
sudo -u postgres psql -d edito_prod -c "GRANT ALL ON SCHEMA public TO edito_user;"
```

> Note : ne pas utiliser `\c edito_prod` dans psql interactif — utiliser
> `psql -d edito_prod -c "..."` directement depuis le shell.

## Variables d'environnement

Créer `/home/edito/edito/.env` :

```bash
DJANGO_SETTINGS_MODULE=config.settings.production
SECRET_KEY=<python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())">
DEBUG=False
ALLOWED_HOSTS=edito-revue.fr,www.edito-revue.fr,83.228.221.204
HTTPS_ENABLED=True

DB_NAME=edito_prod
DB_USER=edito_user
DB_PASSWORD=<mot de passe généré>
DB_HOST=localhost
DB_PORT=5432

STATIC_ROOT=/home/edito/edito/staticfiles
MEDIA_ROOT=/home/edito/edito/media
LOG_FILE=/var/log/edito/edito.log

CSRF_TRUSTED_ORIGINS=https://edito-revue.fr,https://www.edito-revue.fr

# Email SMTP — Infomaniak
# Créer une adresse dédiée dans le panel Infomaniak (ex. noreply@votredomaine.fr)
# Paramètres SMTP Infomaniak : mail.infomaniak.com, port 587, STARTTLS
EMAIL_HOST=mail.infomaniak.com
EMAIL_PORT=587
EMAIL_HOST_USER=noreply@votredomaine.fr
EMAIL_HOST_PASSWORD=
EMAIL_USE_TLS=True
DEFAULT_FROM_EMAIL=noreply@votredomaine.fr
SITE_URL=https://votredomaine.fr
```

Pour vérifier la configuration SMTP après déploiement :

```bash
export DJANGO_SETTINGS_MODULE=config.settings.production
python manage.py send_test_email votre@adresse.fr
```

**Important** : `DJANGO_SETTINGS_MODULE` dans `.env` n'est pas lu par
`manage.py` (qui utilise `os.environ.setdefault`). Pour les commandes
manuelles, toujours exporter explicitement :

```bash
export DJANGO_SETTINGS_MODULE=config.settings.production
```

## Setup initial

```bash
# Se connecter en tant qu'edito
sudo su - edito

# Cloner le repo
git clone https://github.com/Hsbtqemy/larevue.git edito
cd edito

# Virtualenv et dépendances
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements/production.txt

# Créer les dossiers
mkdir -p staticfiles media

# Créer le .env (voir section Variables d'environnement), lisible par edito seulement
nano .env
chmod 600 .env

# Exporter le settings module pour les commandes manage.py
export DJANGO_SETTINGS_MODULE=config.settings.production

# Build Tailwind et collectstatic
npm install
npm run build:css
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py createsuperuser

exit  # retour à ubuntu
```

## Logs

```bash
sudo mkdir -p /var/log/edito
sudo chown edito:www-data /var/log/edito
sudo chmod 750 /var/log/edito
```

Django limite la taille de `edito.log`. Pour les journaux de gunicorn, `/etc/logrotate.d/edito`
garde six mois :

```
/var/log/edito/access.log /var/log/edito/error.log {
    su edito www-data
    weekly
    rotate 26
    compress
    delaycompress
    missingok
    notifempty
    copytruncate
}
```

## Configuration gunicorn (systemd)

`/etc/systemd/system/edito.service` :

```ini
[Unit]
Description=Gunicorn daemon for Edito
After=network.target

[Service]
User=edito
Group=www-data
WorkingDirectory=/home/edito/edito
EnvironmentFile=/home/edito/edito/.env
Environment=DJANGO_SETTINGS_MODULE=config.settings.production
ExecStart=/home/edito/edito/venv/bin/gunicorn \
          --workers 3 \
          --forwarded-allow-ips="*" \
          --bind unix:/home/edito/edito/edito.sock \
          --access-logfile /var/log/edito/access.log \
          --error-logfile /var/log/edito/error.log \
          config.wsgi:application
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now edito
sudo systemctl status edito
```

## Configuration nginx

Config initiale dans `/etc/nginx/sites-available/edito` (avant certbot) :

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name edito-revue.fr www.edito-revue.fr;

    client_max_body_size 25M;

    location = /favicon.ico { access_log off; log_not_found off; }

    location /.well-known/acme-challenge/ {
        root /var/www/html;
    }

    location /static/ {
        alias /home/edito/edito/staticfiles/;
        expires 30d;
        add_header Cache-Control "public, immutable";
    }

    # Seules les images sont servies directement. Les autres fichiers passent par
    # Edito, qui vérifie qui les demande.
    location /media/issues/covers/ {
        alias /home/edito/edito/media/issues/covers/;
    }

    location /media/journals/logos/ {
        alias /home/edito/edito/media/journals/logos/;
    }

    location /media/ {
        return 404;
    }

    location / {
        include proxy_params;
        proxy_pass http://unix:/home/edito/edito/edito.sock;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/edito /etc/nginx/sites-enabled/
sudo rm /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx
```

## HTTPS — certbot

Prérequis : domaine pointant sur le VPS, nginx rechargé avec la config ci-dessus.

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d edito-revue.fr -d www.edito-revue.fr
```

Certbot modifie automatiquement la config nginx pour ajouter le bloc HTTPS et
la redirection HTTP→HTTPS. Mettre à jour `.env` puis redémarrer :

```bash
# Dans .env : HTTPS_ENABLED=True + CSRF_TRUSTED_ORIGINS=https://edito-revue.fr,...
sudo systemctl restart edito
```

**Important** : ouvrir le port 443 dans le firewall réseau Infomaniak
(Manager → VPS → Régler le Firewall) — distinct d'UFW.

Le renouvellement automatique passe par un timer systemd. Sur le serveur actuel, certbot vient de snap :

```bash
sudo certbot renew --dry-run   # tester le renouvellement
systemctl list-timers snap.certbot.renew.timer
```

Certificat actuel : `/etc/letsencrypt/live/edito-revue.fr/`. `sudo certbot certificates` donne sa date d'expiration.

## Commandes Django utiles (depuis ubuntu)

```bash
# Alias pratique à ajouter dans ~/.bashrc
alias edito-manage='sudo -u edito bash -c "cd /home/edito/edito && source venv/bin/activate && DJANGO_SETTINGS_MODULE=config.settings.production python manage.py"'

# Exemples
edito-manage migrate
edito-manage createsuperuser
edito-manage shell
```

## Procédure de mise à jour

```bash
sudo -u edito git -C /home/edito/edito pull
sudo -u edito bash -c "cd /home/edito/edito && source venv/bin/activate && pip install -r requirements/production.txt"
sudo -u edito bash -c "cd /home/edito/edito && npm install && npm run build:css"
sudo -u edito bash -c "cd /home/edito/edito && source venv/bin/activate && DJANGO_SETTINGS_MODULE=config.settings.production python manage.py migrate"
sudo -u edito bash -c "cd /home/edito/edito && source venv/bin/activate && DJANGO_SETTINGS_MODULE=config.settings.production python manage.py collectstatic --clear --noinput"
sudo systemctl restart edito
```

## Logs utiles

```bash
sudo tail -f /var/log/edito/edito.log      # logs Django
sudo tail -f /var/log/edito/error.log      # logs gunicorn
sudo tail -f /var/log/edito/access.log     # accès HTTP
sudo tail -f /var/log/nginx/error.log      # erreurs nginx
sudo journalctl -u edito -f                # journal systemd
```

## Rappels automatiques relecteurs

La commande `send_reminders` envoie un rappel email aux relecteurs dont la deadline approche et qui n'ont pas encore déposé leur relecture. Chaque relecture reçoit un ou deux rappels automatiques, selon le réglage de la revue. Un envoi manqué ou en échec est retenté au passage suivant, jusqu'à la deadline.

Les délais se règlent par revue, dans « Modifier la revue » → « Emails & relances ». Laisser le premier délai vide désactive les rappels automatiques de cette revue ; laisser le second vide limite à un seul rappel.

**Configurer le cron** (à ajouter avec `sudo -u edito crontab -e`) :

```
# Rappels relecteurs — tous les jours à 8h
0 8 * * * cd /home/edito/edito && DJANGO_SETTINGS_MODULE=config.settings.production venv/bin/python manage.py send_reminders >> /home/edito/reminders.log 2>&1
```

**Tester sans envoyer :**

```bash
python manage.py send_reminders --dry-run
```

## Effacement des données supprimées

Ce qu'on supprime dans Edito (revue, numéro, article, relecture) disparaît aussitôt de l'interface, mais reste
30 jours sur le serveur. La commande `purge_deleted` efface ensuite, **sans retour possible** :

- ce qui a été supprimé il y a plus de 30 jours, avec tout son contenu ;
- les fichiers qu'aucune fiche ne cite depuis plus de 30 jours, comme une couverture remplacée. Le délai part du
  premier passage de la commande après le remplacement ;
- les demandes d'accès de plus d'un an.

Ces durées sont annoncées dans la page « Données personnelles » : modifier les deux ensemble.

**Voir ce qui serait effacé, sans rien effacer** (`-v 2` ajoute la liste des fichiers) :

```bash
python manage.py purge_deleted --dry-run -v 2
```

**Configurer le cron** (à ajouter avec `sudo -u edito crontab -e`), après la sauvegarde de 2h30 :

```
# Effacement des données supprimées — tous les jours à 4h
0 4 * * * cd /home/edito/edito && DJANGO_SETTINGS_MODULE=config.settings.production venv/bin/python manage.py purge_deleted >> /home/edito/logs/purge.log 2>&1
```

## Sauvegarde automatique (Backblaze B2)

Backup quotidien à 2h30 via cron, configuré sur l'utilisateur `edito`.

**Composants :**
- rclone configuré avec le remote `b2-edito` → bucket `edito-backups-828`
- Script : `/home/edito/scripts/backup.sh`, installé par `scripts/serveur/edito-chiffrement.sh`
- Chiffrement : les fichiers envoyés (`.age`) sont chiffrés avec la clé publique `/home/edito/scripts/backup.pub`.
  Le serveur ne peut pas les déchiffrer. Les copies locales ne sont pas chiffrées.
- Clé privée : `edito-cle.age`, elle-même protégée par une phrase secrète. **Garder les deux hors du serveur**
  (gestionnaire de mots de passe) : sans elles, les sauvegardes de Backblaze sont perdues. Ne pas mettre la clé
  dans le bucket, dont les fichiers sont effacés après 90 jours.
- Logs : `/home/edito/backups/backup.log`
- Rétention locale : 7 jours ; rétention B2 : 90 jours, réglée dans « Lifecycle Settings »
  du bucket (fichiers masqués après 90 jours, supprimés 1 jour plus tard). Cette durée est annoncée dans la
  page « Données personnelles » : modifier les deux ensemble.

**Vérifier les backups :**

```bash
sudo -u edito rclone ls b2-edito:edito-backups-828
cat /home/edito/backups/backup.log
```

**Relancer manuellement :**

```bash
sudo -u edito /home/edito/scripts/backup.sh
```

**Installer le chiffrement, ou refaire l'essai de restauration** (demande la phrase secrète, compare une base
d'essai à celle du site, puis l'efface). Copier le script et `edito-cle.age` dans un même dossier, puis :

```bash
sudo bash edito-chiffrement.sh
```

## Changer les secrets

`scripts/serveur/edito-secrets.py` change un secret à la fois, redémarre Edito et remet l'ancien si le site ne
répond plus. Aucun secret ne s'affiche. Le lancer depuis une copie hors du dossier d'Edito.

```bash
sudo python3 -I edito-secrets.py cle    # SECRET_KEY : déconnecte tout le monde, annule les liens envoyés
sudo python3 -I edito-secrets.py base   # mot de passe PostgreSQL
sudo python3 -I edito-secrets.py mail   # mot de passe e-mail, à créer d'abord chez Infomaniak
sudo python3 -I edito-secrets.py retour cle|base|mail   # remet la valeur d'avant
sudo python3 -I edito-secrets.py fin    # efface la copie des anciens secrets
```

## Restauration depuis Backblaze B2

### Étape 1 — Lister et télécharger les sauvegardes

```bash
sudo -u edito rclone ls b2-edito:edito-backups-828

# Télécharger les fichiers voulus (remplacer YYYYMMDD_HHMMSS)
sudo -u edito rclone cat b2-edito:edito-backups-828/edito_db_YYYYMMDD_HHMMSS.sql.gz.age > edito_db.age
sudo -u edito rclone cat b2-edito:edito-backups-828/edito_files_YYYYMMDD_HHMMSS.tar.gz.age > edito_files.age

# Déchiffrer avec la clé privée (demande la phrase secrète ; sudo apt install age si besoin)
age -d -i edito-cle.age edito_db.age > /tmp/edito_db_YYYYMMDD_HHMMSS.sql.gz
age -d -i edito-cle.age edito_files.age > /tmp/edito_files_YYYYMMDD_HHMMSS.tar.gz
```

Les sauvegardes antérieures au chiffrement n'ont pas l'extension `.age` et se téléchargent directement dans `/tmp`.
Effacer les copies de `/tmp` une fois la restauration vérifiée.

### Étape 2 — Restaurer la base de données

```bash
# Arrêter l'app pour éviter les écritures concurrentes
sudo systemctl stop edito

# Décompresser et importer
gunzip /tmp/edito_db_YYYYMMDD_HHMMSS.sql.gz
sudo -u postgres psql -d edito_prod -f /tmp/edito_db_YYYYMMDD_HHMMSS.sql
```

### Étape 3 — Restaurer les fichiers uploadés

```bash
# Sauvegarder le media actuel
sudo mv /home/edito/edito/media /home/edito/edito/media.bak

# Extraire l'archive
sudo -u edito tar xzf /tmp/edito_files_YYYYMMDD_HHMMSS.tar.gz -C /home/edito/edito/
```

### Étape 4 — Redémarrer et vérifier

```bash
sudo systemctl start edito
sudo systemctl status edito
```

Tester que l'app répond sur https://edito-revue.fr et que les données sont bien là.

> **Note sur les erreurs `ALTER TABLE … OWNER TO edito_user`** : ces lignes
> échouent si le rôle `edito_user` n'existe pas encore (ex. restauration sur
> une machine fraîche). Elles sont non bloquantes — les données sont importées
> normalement. Relancer les `CREATE USER` / `GRANT` de la section "Base de
> données" si nécessaire, puis vérifier que les sequences et FK sont intactes.

---

## Test de restauration — 2026-04-28

Test complet réalisé en local (macOS, PostgreSQL 17 Homebrew) à partir du
backup du 28 avril 2026 (`edito_db_20260428_023002.sql.gz` +
`edito_files_20260428_023002.tar.gz`).

**Résultats :**

| Vérification | Résultat |
|---|---|
| 23 tables créées | ✓ |
| 4 utilisateurs, 2 revues, 4 membres | ✓ |
| 3 numéros, 3 articles | ✓ |
| 1 document (issue_documents) | ✓ |
| Fichier media extrait et cohérent avec la DB | ✓ |
| Séquences (`setval`) restaurées | ✓ |
| Erreurs `ALTER OWNER TO edito_user` | non bloquant (rôle absent en local) |

**Conclusion** : les backups B2 sont restaurables et intègres. Procédure
validée — aucune modification de la procédure nécessaire.
