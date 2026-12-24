from pathlib import Path

from decouple import Csv, config

# PROJECT ROOT : config/settings/base.py -> config/settings/ -> config/ -> project root
BASE_DIR = Path(__file__).resolve().parent.parent.parent

SECRET_KEY = config("SECRET_KEY")
DEBUG = config("DEBUG", default=False, cast=bool)
ALLOWED_HOSTS = config("ALLOWED_HOSTS", default="localhost,127.0.0.1", cast=Csv())

DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "django.contrib.sites",
]

THIRD_PARTY_APPS = [
    "allauth",
    "allauth.account",
    "django_htmx",
    "django_fsm",   # nécessaire pour que ses templates soient découverts
    "fsm_admin",
]

LOCAL_APPS = [
    "apps.core",
    "apps.accounts",
    "apps.journals",
    "apps.contacts",
    "apps.issues",
    "apps.articles",
    "apps.reviews",
    "apps.administration",
    "apps.public",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "apps.core.middleware.SessionExpiredMiddleware",
    "apps.core.middleware.MustChangePasswordMiddleware",
    "apps.core.middleware.ReviewerRedirectMiddleware",
    "apps.core.middleware.CurrentJournalMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.journals.context_processors.user_journals",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": config("DB_NAME", default="editorial_tool"),
        "USER": config("DB_USER", default="postgres"),
        "PASSWORD": config("DB_PASSWORD", default=""),
        "HOST": config("DB_HOST", default="localhost"),
        "PORT": config("DB_PORT", default="5432"),
    }
}

# Partagé entre les processus du serveur : les limites d'essais y sont comptées.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache",
        "OPTIONS": {"MAX_ENTRIES": 10000},
    }
}

AUTH_USER_MODEL = "accounts.User"

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

SITE_ID = 1

# django-allauth (>=65.x)
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_EMAIL_VERIFICATION = "optional"
ACCOUNT_ADAPTER = "apps.accounts.adapters.NoSignupAccountAdapter"
# Application invite-only sans inscription publique : l'anti-énumération n'a pas
# d'intérêt ici et provoque l'envoi d'un email « Compte inconnu » à toute adresse
# saisie sur le formulaire de reset (bots), d'où des bounces vers l'expéditeur.
# Désactivé pour ne plus rien envoyer aux adresses sans compte.
ACCOUNT_PREVENT_ENUMERATION = False
# S'ajoutent aux limites d'allauth (connexion, mot de passe oublié).
ACCOUNT_RATE_LIMITS = {
    "access_request": "5/h/ip",
    "email_change": "5/h/user",
    "invitation_renewal": "3/h/user",
    "email_change_password": "5/5m/user",
}
LOGIN_REDIRECT_URL = "home"
ACCOUNT_LOGOUT_REDIRECT_URL = "account_login"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "fr-fr"
TIME_ZONE = "Europe/Paris"
USE_I18N = True
USE_TZ = True

STATIC_URL = config("STATIC_URL", default="/static/")
STATIC_ROOT = config("STATIC_ROOT", default=str(BASE_DIR / "staticfiles"))
STATICFILES_DIRS = [BASE_DIR / "static"]

MEDIA_URL = config("MEDIA_URL", default="/media/")
MEDIA_ROOT = config("MEDIA_ROOT", default=str(BASE_DIR / "media"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

SITE_URL = config("SITE_URL", default="http://localhost:8000")

# Adresse publiée dans les mentions légales et la page sur les données personnelles.
SITE_CONTACT_EMAIL = config("SITE_CONTACT_EMAIL", default="edito.info@edito-revue.fr")

# Destinataire des demandes d'accès, indépendant de l'adresse d'envoi du site.
ACCESS_REQUEST_EMAIL = config("ACCESS_REQUEST_EMAIL", default=SITE_CONTACT_EMAIL)

# Destinataire des alertes : erreurs du site et tâches de nuit en échec.
ALERT_EMAIL = config("ALERT_EMAIL", default=SITE_CONTACT_EMAIL)
