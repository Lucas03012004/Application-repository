# CleanDrop — Application web et worker asynchrone

CleanDrop est une application de partage d'images qui **détecte et supprime automatiquement les métadonnées cachées** (EXIF, coordonnées GPS, modèle d'appareil). L'utilisateur dépose une image, l'application affiche le nombre de tags EXIF détectés, puis propose le téléchargement d'une version nettoyée.

Ce dépôt contient le code applicatif. L'infrastructure Azure (Terraform) et le rapport sont dans le dépôt infrastructure : `https://github.com/Lucas03012004/Infrastructure-repository`.

## Architecture applicative

```
Navigateur ──► API web FastAPI (VM + Docker)
                 ├─► Blob "uploads"      (image brute)
                 ├─► Table "filemetadata" (statut PENDING, nombre de tags EXIF)
                 └─► Queue "sanitize-jobs" (message de traitement)
                                   │
                                   ▼
               Worker Python (Azure Container Instances)
                 ├─► lit l'image dans "uploads"
                 ├─► écrit l'image nettoyée dans "processed"
                 └─► passe le statut à CLEANED
```

* `web/` : API et interface web **FastAPI**, conteneurisée avec **Docker**, avec instrumentation OpenTelemetry vers Application Insights. Les routes sont `/` (interface), `/upload`, `/download/{id}` et `/health` (sonde du Load Balancer).
* `worker/` : worker **Python** conteneurisé, qui lit la file Azure Queue `sanitize-jobs` et supprime les métadonnées. Il tourne dans Azure Container Instances.

Aucun secret n'est présent dans le code : en production, l'application et le worker s'authentifient auprès d'Azure par **Managed Identity** (`DefaultAzureCredential`).

## Lancer et tester en local (sans Azure)

Lorsque `STORAGE_ACCOUNT_NAME` n'est pas défini, l'API bascule automatiquement en mode mémoire local : le nettoyage est alors fait directement par l'API, ce qui permet de développer et de tester sans Azure.

```bash
cd web
python -m venv .venv
# Windows Git Bash : source .venv/Scripts/activate
# Linux/macOS     : source .venv/bin/activate
pip install -r requirements.txt

# Tests unitaires (y compris le test de suppression EXIF)
pytest -v

# Serveur local sur http://localhost:8000
uvicorn app.main:app --reload --port 8000
```

## Intégration continue

Le workflow `.github/workflows/app-ci.yml` s'exécute sur chaque Pull Request vers `main` : installation des dépendances, tests `pytest`, puis vérification du build des images Docker `web` et `worker`. La branche `main` est protégée : une PR ne peut être fusionnée que si ce contrôle est au vert.

## Déploiement sur Azure

Le déploiement est automatisé par le script `scripts/deploy-app-to-azure.sh` du dépôt infrastructure. Il crée le registre ACR, construit et pousse les deux images, puis déploie le reste de l'infrastructure. Les dépôts doivent être côte à côte (`cloud-project-infra` et `cloud-project-app`) ou le chemin doit être précisé avec `APP_REPO_DIR`. Voir le README du dépôt infrastructure.

Pour construire et pousser les images à la main, une fois le registre créé :

```bash
export MSYS_NO_PATHCONV=1            # Git Bash (Windows)
ACR_NAME=<nom du registre>           # terraform output -raw acr_name
az acr login --name "$ACR_NAME"

docker build -t "$ACR_NAME.azurecr.io/cleandrop-web:1.0.0" web
docker push "$ACR_NAME.azurecr.io/cleandrop-web:1.0.0"

docker build -t "$ACR_NAME.azurecr.io/cleandrop-worker:1.0.0" worker
docker push "$ACR_NAME.azurecr.io/cleandrop-worker:1.0.0"
```