# TP4 — GitOps, ArgoCD et Observabilité pour le Continuous Deployment

Mise en place d'un pipeline de **Continuous Deployment GitOps** avec **ArgoCD** sur Kubernetes, et d'une chaîne d'**observabilité** avec **Prometheus** et **Grafana**. Le dépôt Git est l'**unique source de vérité** (Single Source of Truth) : tout l'état désiré du cluster est décrit ici de façon déclarative.

## Équipe et répartition

| Membre | Rôle | Dossiers |
|---|---|---|
| Personne 1 | Application instrumentée, image Docker, manifestes Kustomize | `app/`, `k8s/` |
| Personne 2 | ArgoCD, Applications, App-of-Apps, scénarios drift et rollback | `argocd/` |
| Personne 3 | Prometheus, Grafana, ServiceMonitors, dashboard, alerting | `monitoring/` |

## Architecture globale

```
 Développeur ── git push ──► GitHub (gitops-tp4)
                                   │
                                   │  pull (polling / refresh)
                                   ▼
                     ┌──────── Cluster Kubernetes (kind) ────────┐
                     │  ArgoCD ──► sync ──► namespace demo-dev   │
                     │     │                  (demo-app x N)     │
                     │     │ /metrics             │ /metrics     │
                     │     ▼                      ▼              │
                     │  Prometheus ◄── ServiceMonitors           │
                     │     │                                     │
                     │     ▼                                     │
                     │  Grafana (dashboard + alertes)            │
                     └───────────────────────────────────────────┘
```

Le déploiement est **pull-based** : aucun outil externe n'a d'accès direct au cluster. C'est ArgoCD, à l'intérieur du cluster, qui lit Git et réconcilie l'état réel avec l'état désiré.

## Structure du dépôt

```
gitops-tp4/
├── app/                      # Application Python instrumentée
│   ├── app.py
│   ├── requirements.txt
│   └── Dockerfile
├── k8s/                      # Manifestes Kubernetes (Kustomize)
│   ├── base/
│   │   ├── deployment.yaml
│   │   ├── service.yaml
│   │   └── kustomization.yaml
│   └── overlays/
│       ├── dev/
│       │   ├── kustomization.yaml
│       │   ├── namespace.yaml
│       │   └── patch-env.yaml
│       └── prod/
│           ├── kustomization.yaml
│           ├── namespace.yaml
│           └── patch-resources.yaml
├── argocd/                   # Définitions des Applications ArgoCD
├── monitoring/               # Stack Prometheus/Grafana, ServiceMonitors, alertes, dashboard
└── README.md
```

---

## 1. Application instrumentée

Petite API **Python / Flask** servie par **Gunicorn**, qui expose ses propres métriques Prometheus.

### Endpoints

| Endpoint | Rôle |
|---|---|
| `GET /` | Renvoie un message, la version, l'environnement et le nom du pod |
| `GET /health` | Utilisé par les probes readiness et liveness |
| `GET /error` | Renvoie volontairement une erreur 500 (pour simuler un taux d'erreurs) |
| `GET /metrics` | Métriques au format Prometheus |

### Métriques exposées

| Métrique | Type | Labels | Usage |
|---|---|---|---|
| `app_http_requests_total` | Counter | `method`, `endpoint`, `status` | Débit et taux d'erreurs 5xx |
| `app_http_request_duration_seconds` | Histogram | `endpoint` | Latence (percentiles) |
| `app_info` | Gauge | `version`, `env` | Version déployée (corrélation avec les déploiements GitOps) |

### Choix techniques
- **Un seul worker Gunicorn** (avec 4 threads) : `prometheus_client` garde les compteurs en mémoire par processus. Avec plusieurs workers, `/metrics` renverrait des valeurs incohérentes.
- **Version intégrée à l'image** via `--build-arg APP_VERSION` : `v1` et `v2` répondent différemment, ce qui rend le déploiement continu visible.
- **Utilisateur non-root** (UID 1000) dans l'image.

## 2. Image Docker

Image publiée sur Docker Hub : **`nerminecheriaa22/demo-app`**, avec les tags `v1` et `v2`.

```bash
docker build --build-arg APP_VERSION=v1 -t nerminecheriaa22/demo-app:v1 app/
docker push nerminecheriaa22/demo-app:v1

docker build --build-arg APP_VERSION=v2 -t nerminecheriaa22/demo-app:v2 app/
docker push nerminecheriaa22/demo-app:v2
```

On n'utilise **jamais `latest`**. Avec un tag mobile, Git ne décrit plus l'état exact du cluster : ArgoCD ne voit aucun changement à synchroniser, l'historique perd sa valeur et le rollback devient impossible. Chaque tag correspond à une version précise et reproductible.

## 3. Manifestes Kubernetes (Kustomize)

### Pourquoi Kustomize
- Natif dans `kubectl` (`kubectl kustomize`, `kubectl apply -k`) et supporté directement par ArgoCD.
- Pas de templating : les manifestes restent du YAML Kubernetes valide et lisible.
- Le modèle **base + overlays** évite de dupliquer le YAML entre environnements.

Helm serait plus adapté pour distribuer un package paramétrable à des tiers. Pour quelques environnements internes, Kustomize est plus simple.

### Base
Contient ce qui est commun à tous les environnements : le `Deployment` et le `Service` (`ClusterIP`, port 80 vers le port nommé `http`).

### Overlays

| Paramètre | dev | prod |
|---|---|---|
| Namespace | `demo-dev` | `demo-prod` |
| Label `environment` | `dev` | `prod` |
| Réplicas | 2 | 3 |
| `APP_ENV` | `dev` | `prod` |
| Requests CPU / mémoire | 50m / 64Mi | 100m / 128Mi |
| Limits CPU / mémoire | 200m / 128Mi | 500m / 256Mi |
| Tag d'image | `v1` | `v1` |

Promouvoir une version de dev vers prod revient à changer le `newTag` dans l'overlay prod, par un commit.

### Vérification du rendu
```bash
kubectl kustomize k8s/overlays/dev
diff <(kubectl kustomize k8s/overlays/dev) <(kubectl kustomize k8s/overlays/prod)
```

### Bonnes pratiques appliquées

| Élément | Valeur | Pourquoi |
|---|---|---|
| `readinessProbe` | `GET /health` | Le pod ne reçoit du trafic qu'une fois prêt |
| `livenessProbe` | `GET /health` | Redémarrage automatique si le conteneur est bloqué |
| `resources` | requests et limits | Ordonnancement prévisible, pas de pod qui consomme tout le nœud |
| `strategy` | `maxSurge: 1`, `maxUnavailable: 0` | Rolling update sans interruption : les anciens pods restent tant que les nouveaux ne sont pas prêts |
| `progressDeadlineSeconds` | `60` | Un rollout bloqué est déclaré en échec en 60 s (au lieu de 600 s), donc ArgoCD passe rapidement en `Degraded` |
| `revisionHistoryLimit` | `5` | Garde un historique de ReplicaSets limité |
| `securityContext` | `runAsNonRoot`, `allowPrivilegeEscalation: false` | Réduction de la surface d'attaque |

### Informations utiles pour ArgoCD et le monitoring
- Chemins à synchroniser : `k8s/overlays/dev` et `k8s/overlays/prod`
- Service : `demo-app`, port nommé `http`
- Label de sélection : `app.kubernetes.io/name: demo-app`
- Métriques applicatives : chemin `/metrics`

---

## 4. ArgoCD et GitOps

> Section à compléter par la personne 2 : installation d'ArgoCD, Application(s) avec `automated` (`prune: true`, `selfHeal: true`), pattern App-of-Apps.

## 5. Observabilité (Prometheus et Grafana)

La supervision est elle aussi déployée en GitOps : deux Applications ArgoCD sont ajoutées dans `argocd/applications/`, donc la Root Application (App-of-Apps) les crée automatiquement.

| Application ArgoCD | Source | Contenu |
|---|---|---|
| `kube-prometheus-stack` | Chart Helm `prometheus-community/kube-prometheus-stack` (version figée) + `monitoring/kube-prometheus-stack/values.yaml` | Prometheus Operator, Prometheus, Grafana, Alertmanager, kube-state-metrics, node-exporter |
| `monitoring-config` | `monitoring/config` (Kustomize) | ServiceMonitors, PrometheusRule, dashboard Grafana |

```
monitoring/
├── kube-prometheus-stack/values.yaml     # valeurs du chart (adaptées à kind)
└── config/
    ├── kustomization.yaml
    ├── servicemonitor-demo-app.yaml      # scrape /metrics de demo-app (dev + prod)
    ├── servicemonitor-argocd.yaml        # métriques d'ArgoCD (controller, server, repo-server)
    ├── prometheusrule-demo-app.yaml      # règles d'alerte
    └── dashboards/gitops-tp4.json        # dashboard chargé par le sidecar Grafana
```

Choix techniques :
- `ServerSideApply=true` : les CRD du Prometheus Operator sont trop volumineuses pour un `kubectl apply` classique.
- `serviceMonitorSelectorNilUsesHelmValues: false` : Prometheus prend tous les ServiceMonitors, sans exiger le label `release`.
- `kubeControllerManager`, `kubeScheduler`, `kubeEtcd`, `kubeProxy` désactivés : non joignables dans kind, ils généreraient de fausses alertes.
- Le dashboard est un ConfigMap labellisé `grafana_dashboard: "1"`, chargé automatiquement par le sidecar Grafana : il est versionné dans Git comme le reste.

Accès :
```bash
kubectl -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80
kubectl -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090:9090
kubectl -n monitoring get secret kube-prometheus-stack-grafana -o jsonpath="{.data.admin-password}" | base64 -d
```

### Requêtes PromQL utilisées

| Panneau | Requête |
|---|---|
| État de santé ArgoCD | `sum by (health_status) (argocd_app_info)` |
| État de synchronisation ArgoCD | `sum by (sync_status) (argocd_app_info)` |
| Historique des synchronisations | `sum by (name, phase) (increase(argocd_app_sync_total[5m]))` |
| Appels Git du repo-server | `sum by (request_type) (increase(argocd_git_request_total[5m]))` |
| Pods désirés / disponibles / indisponibles | `kube_deployment_spec_replicas`, `kube_deployment_status_replicas_available`, `kube_deployment_status_replicas_unavailable` (`deployment="demo-app"`) |
| Pods en erreur / redémarrages | `kube_pod_container_status_waiting_reason{reason=~"ErrImagePull\|ImagePullBackOff\|CrashLoopBackOff"}`, `increase(kube_pod_container_status_restarts_total[5m])` |
| CPU des conteneurs | `sum by (pod) (rate(container_cpu_usage_seconds_total{container="demo-app"}[2m]))` |
| Mémoire des conteneurs | `sum by (pod) (container_memory_working_set_bytes{container="demo-app"})` |
| Débit HTTP | `sum by (namespace, endpoint) (rate(app_http_requests_total[1m]))` |
| Taux d'erreurs 5xx (%) | `100 * sum(rate(app_http_requests_total{status=~"5.."}[1m])) / sum(rate(app_http_requests_total[1m]))` |
| Latence p95 | `histogram_quantile(0.95, sum by (le, namespace) (rate(app_http_request_duration_seconds_bucket[5m])))` |
| Version déployée / pods par version | `count by (namespace, version) (app_info)` |

### Règles d'alerte

| Alerte | Condition | Durée |
|---|---|---|
| `ArgoCDAppDegraded` | Application ArgoCD ni `Healthy` ni `Progressing` | 2 min |
| `ArgoCDAppOutOfSync` | Application ArgoCD `OutOfSync` | 2 min |
| `PodImagePullBackOff` | pod demo-app en `ErrImagePull`, `ImagePullBackOff` ou `CrashLoopBackOff` | 1 min |
| `DemoAppPodsUnavailable` | pods disponibles < pods désirés | 2 min |
| `DemoAppHighErrorRate` | plus de 5 % de réponses 5xx | 1 min |

---|---|
| Débit | `sum by (namespace, endpoint) (rate(app_http_requests_total[1m]))` |
| Taux d'erreurs 5xx (%) | `100 * sum by (namespace) (rate(app_http_requests_total{status=~"5.."}[1m])) / sum by (namespace) (rate(app_http_requests_total[1m]))` |
| Latence p95 | `histogram_quantile(0.95, sum by (le, namespace) (rate(app_http_request_duration_seconds_bucket[5m])))` |
| Version déployée | `count by (namespace, version) (app_info)` |
| Pods disponibles | `kube_deployment_status_replicas_available{deployment="demo-app"}` |
| État ArgoCD | `argocd_app_info` (labels `sync_status`, `health_status`) |
| Synchronisations | `sum by (name, phase) (increase(argocd_app_sync_total[5m]))` |
| Erreurs d'image | `kube_pod_container_status_waiting_reason{reason=~"ErrImagePull\|ImagePullBackOff"}` |

### Règles d'alerte

| Alerte | Condition | Durée |
|---|---|---|
| `DemoAppHighErrorRate` | plus de 5 % de réponses 5xx | 1 min |
| `DemoAppPodsUnavailable` | pods disponibles < pods désirés | 2 min |
| `ArgoCDAppDegraded` | `health_status` ni `Healthy` ni `Progressing` | 1 min |
| `ArgoCDAppOutOfSync` | `sync_status="OutOfSync"` | 5 min |

---

## 6. Scénarios de démonstration

| # | Scénario | Action | Résultat attendu |
|---|---|---|---|
| 1 | Déploiement continu | `newTag: v1` → `v2` (ou réplicas 2 → 4) dans `k8s/overlays/dev`, puis `git push` | ArgoCD synchronise automatiquement, `curl /` renvoie `v2` |
| 2 | Drift et self-heal | `kubectl delete deployment demo-app -n demo-dev` | ArgoCD détecte l'écart et recrée la ressource |
| 3 | Sync vs Health | `newTag: v999-inexistant`, puis `git push` | **Synced** (le cluster correspond à Git) mais **Degraded** (`ImagePullBackOff`) ; les anciens pods continuent de servir grâce à `maxUnavailable: 0` |
| 4 | Rollback | Désactiver l'Auto-Sync, puis rollback depuis *History and Rollback* | Retour à la version stable ; la correction durable est un `git revert` |
| 5 | Corrélation et alerting | Image invalide poussée dans Git, puis `git revert` | Courbes Grafana (pods, santé ArgoCD, syncs) qui évoluent, `PodImagePullBackOff` et `ArgoCDAppDegraded` en `Firing` puis retour à `Normal` après le revert |

### Pourquoi Synced mais Degraded (scénario 3)
Le **Sync Status** compare le manifeste appliqué dans le cluster avec Git : ils sont identiques, donc `Synced`. Le **Health Status** évalue l'état réel des ressources : l'image n'existe pas, le rollout n'aboutit pas avant `progressDeadlineSeconds`, donc `Degraded`. ArgoCD a fait exactement ce qui était demandé : c'est le contenu de Git qui est faux.

### Rollback et Auto-Sync (scénario 4)
ArgoCD refuse un rollback depuis l'interface tant que l'Auto-Sync est activé, car il réappliquerait aussitôt le dernier commit de Git. Il faut désactiver l'Auto-Sync, faire le rollback, puis corriger Git (`git revert`) avant de le réactiver. Sinon, l'erreur revient à la prochaine synchronisation.

## 7. Sécurité et bonnes pratiques

- Déploiement **pull-based** : aucun identifiant du cluster n'est exposé à l'extérieur.
- Images **versionnées**, jamais `latest`.
- Conteneurs **non-root**, sans escalade de privilèges.
- **Requests et limits** sur tous les conteneurs.
- Tout changement passe par un **commit** : historique, revue et retour arrière possibles.

## Lancer le projet en local

```bash
# Cluster
kind create cluster --name gitops

# Test manuel des manifestes (avant ArgoCD)
kubectl apply -k k8s/overlays/dev
kubectl -n demo-dev get pods
kubectl -n demo-dev port-forward svc/demo-app 8080:80
curl http://localhost:8080/
kubectl delete -k k8s/overlays/dev   # ensuite, c'est ArgoCD qui déploie
```
