# GKE Workload Identity: keyless pod access to a GCS bucket

A hands-on tutorial that gives one Kubernetes pod read-only access to one Cloud Storage bucket, **with no service account JSON keys**. It uses Workload Identity Federation for GKE, and IAM is granted directly to the Kubernetes ServiceAccount (KSA).

📘 **Step-by-step guide:** [doc/GKE Workload Identity Pod access to a GCS bucket.md](doc/GKE%20Workload%20Identity%20Pod%20access%20to%20a%20GCS%20bucket.md). Every command is given for both Linux/macOS (bash) and Windows (PowerShell).

---

## Contents

- [Why Workload Identity?](#why-workload-identity)
- [What you'll build](#what-youll-build)
- [How it works](#how-it-works)
  - [Architecture](#architecture)
  - [Token flow](#token-flow-what-happens-when-the-pod-calls-gcs)
  - [The identity string](#the-identity-string)
- [Tutorial steps at a glance](#tutorial-steps-at-a-glance)
- [What the tests prove](#what-the-tests-prove)
- [Optional: GSA impersonation variant](#optional-gsa-impersonation-variant)
- [Scoping the grant](#scoping-the-grant)
- [Prerequisites](#prerequisites)
- [Quick start](#quick-start)
- [Troubleshooting](#troubleshooting)
- [Cleanup](#cleanup)
- [Repository layout](#repository-layout)

---

## Why Workload Identity?

Without Workload Identity, a pod usually gets Google credentials in one of two ways, and neither is good:

| Approach | Problem |
| --- | --- |
| Export a GSA JSON key and mount it as a Secret | Long-lived secret that can leak, must be rotated, and is hard to audit |
| Use the node's service account | Every pod on the node gets the same, usually broad, permissions |

With Workload Identity, each pod gets **short-lived tokens tied to its own KSA**. Nothing is stored, nothing needs rotating, and permissions are as narrow as one KSA on one bucket.

```mermaid
flowchart LR
    subgraph Before["❌ Before: key files / node SA"]
        direction TB
        P1[Pod A] --> K[(JSON key<br/>in a Secret)]
        P2[Pod B] --> N[Node service account<br/>shared by all pods]
        K --> G1[Google APIs]
        N --> G1
    end

    subgraph After["✅ After: Workload Identity"]
        direction TB
        P3[Pod A<br/>KSA: gcs-reader] --> M[GKE metadata server]
        P4[Pod B<br/>KSA: default] --> M
        M -->|short-lived token<br/>per KSA| G2[Google APIs]
    end

    Before ~~~ After
```

---

## What you'll build

```mermaid
flowchart TB
    subgraph GCP["Google Cloud project"]
        subgraph GKE["GKE Autopilot cluster: wi-demo (europe-west2)"]
            subgraph NS["Namespace: wi-demo"]
                KSA1["KSA: gcs-reader"]
                KSA2["KSA: default"]
                POD1["Pod: gcs-test<br/>image: google/cloud-sdk:slim"]
                POD2["Pod: other<br/>(temporary)"]
                POD1 -. runs as .-> KSA1
                POD2 -. runs as .-> KSA2
            end
        end

        subgraph GCS["Cloud Storage"]
            B[("Bucket: PROJECT_ID-wi-demo<br/>uniform bucket-level access<br/>📄 hello.txt")]
        end

        IAM{{"Bucket IAM policy<br/>roles/storage.objectViewer →<br/>principal://…/ns/wi-demo/sa/gcs-reader"}}
    end

    POD1 -->|"✅ list / read"| B
    POD1 -->|"⛔ write (403)"| B
    POD2 -->|"⛔ list (403)"| B
    IAM --- B
```

Resources the tutorial creates:

| Resource | Name | Purpose |
| --- | --- | --- |
| GKE Autopilot cluster | `wi-demo` | Workload Identity is always on in Autopilot |
| Cloud Storage bucket | `<PROJECT_ID>-wi-demo` | Target bucket, IAM-only access |
| Object | `hello.txt` | Test file to read |
| Namespace | `wi-demo` | Part of the KSA identity |
| Kubernetes ServiceAccount | `gcs-reader` | The identity that gets access |
| IAM binding (on the bucket) | `roles/storage.objectViewer` | The **only** grant in the direct-access approach |
| Pod | `gcs-test` | Runs `gcloud` as `gcs-reader` |
| *(optional)* Google service account | `wi-demo-gsa` | Only for the impersonation variant |

---

## How it works

### Architecture

Every node in a Workload Identity cluster runs the **GKE metadata server** (a DaemonSet). It intercepts the pod's calls to the standard metadata address `169.254.169.254`, works out which KSA the pod runs as, and swaps that KSA's identity for a Google access token.

```mermaid
flowchart LR
    subgraph Node["GKE node"]
        POD["Pod gcs-test<br/>(KSA gcs-reader)"]
        MDS["GKE metadata server<br/>(DaemonSet)"]
        POD -->|"1 · GET token<br/>169.254.169.254"| MDS
    end

    API["Kubernetes API server<br/>(cluster OIDC issuer)"]
    STS["Security Token Service<br/>sts.googleapis.com"]
    GCS[("Cloud Storage<br/>bucket")]
    IAM{{"Bucket IAM policy"}}

    MDS -->|"2 · KSA token<br/>(signed JWT)"| API
    MDS -->|"3 · exchange KSA token<br/>for federated token"| STS
    STS -->|"4 · access token for<br/>PROJECT_ID.svc.id.goog"| MDS
    MDS -->|"5 · access token"| POD
    POD -->|"6 · storage API call<br/>+ Bearer token"| GCS
    GCS -->|"7 · does principal have<br/>storage.objects.get?"| IAM
```

### Token flow: what happens when the pod calls GCS

```mermaid
sequenceDiagram
    autonumber
    participant App as gcloud in pod<br/>(KSA wi-demo/gcs-reader)
    participant MDS as GKE metadata server<br/>(on the node)
    participant K8s as Kubernetes API server
    participant STS as Google STS
    participant GCS as Cloud Storage
    participant IAM as Bucket IAM policy

    App->>MDS: GET /computeMetadata/v1/.../token
    MDS->>MDS: Identify pod by source IP → namespace + KSA
    MDS->>K8s: Request a token for KSA gcs-reader
    K8s-->>MDS: Signed KSA JWT (issuer = cluster)
    MDS->>STS: Token exchange (KSA JWT, pool PROJECT_ID.svc.id.goog)
    STS-->>MDS: Federated access token (short-lived)
    MDS-->>App: access_token
    App->>GCS: GET gs://BUCKET/hello.txt (Bearer token)
    GCS->>IAM: principal://…/subject/ns/wi-demo/sa/gcs-reader<br/>has storage.objects.get?
    IAM-->>GCS: Yes (roles/storage.objectViewer)
    GCS-->>App: "hello from workload identity"
```

The pod never sees a key. Client libraries and `gcloud` find the metadata server automatically (Application Default Credentials), so application code needs no changes.

### The identity string

The member you grant in IAM is built from **your project number, project ID, namespace and KSA name**. A typo in any part means a 403 that persists.

```text
principal://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/my-project.svc.id.goog/subject/ns/wi-demo/sa/gcs-reader
                                        └─ PROJECT_NUMBER ─┘                                └──── PROJECT_ID ────┘           └ NAMESPACE ┘ └── KSA ──┘
                                                                                            └──── workload identity pool ───┘
```

```mermaid
flowchart LR
    A["PROJECT_NUMBER<br/>123456789012"] --> M
    B["PROJECT_ID.svc.id.goog<br/>(workload pool)"] --> M
    C["Namespace<br/>wi-demo"] --> M
    D["KSA<br/>gcs-reader"] --> M
    M["principal://…/subject/ns/wi-demo/sa/gcs-reader"] --> R["roles/storage.objectViewer<br/>on gs://PROJECT_ID-wi-demo"]
```

---

## Tutorial steps at a glance

```mermaid
flowchart TD
    S1["<b>Step 1</b> · Set variables<br/>enable container, storage, iamcredentials APIs"]
    S2["<b>Step 2</b> · Create GKE Autopilot cluster<br/>(Workload Identity on) · get-credentials"]
    S3["<b>Step 3</b> · Create bucket (uniform access)<br/>upload hello.txt"]
    S4["<b>Step 4</b> · Create namespace wi-demo<br/>and KSA gcs-reader"]
    S5["<b>Step 5</b> · Grant objectViewer on the bucket<br/>to the KSA principal://"]
    S6["<b>Step 6</b> · Deploy pod gcs-test<br/>run tests 1–4"]
    OPT["<i>Optional</i> · GSA impersonation variant"]
    CL["<b>Cleanup</b> · delete cluster, bucket, GSA"]

    S1 --> S2 --> S3 --> S4 --> S5 --> S6
    S6 --> OPT --> CL
    S6 --> CL

    N1>"⏱ cluster creation 5–10 min"] -.- S2
    N2>"⏱ IAM propagation up to ~7 min"] -.- S5
```

| Step | What you do | Check |
| --- | --- | --- |
| 1 | Set `PROJECT_ID`, `PROJECT_NUMBER`, `REGION`, `CLUSTER`, `BUCKET`, `NAMESPACE`, `KSA`; enable APIs | `echo` prints the ID and number |
| 2 | `gcloud container clusters create-auto` + `get-credentials` | `workloadIdentityConfig.workloadPool` = `<PROJECT_ID>.svc.id.goog` |
| 3 | Create bucket with `--uniform-bucket-level-access`; upload `hello.txt` | `gcloud storage ls` shows the file |
| 4 | `kubectl create namespace` + `kubectl create serviceaccount` | Both exist, no annotation needed |
| 5 | `gcloud storage buckets add-iam-policy-binding` with the `principal://` member | `get-iam-policy` shows the binding |
| 6 | Apply pod `gcs-test` with `serviceAccountName: gcs-reader` | Tests 1–4 below |

---

## What the tests prove

```mermaid
flowchart LR
    subgraph Pods
        T["Pod gcs-test<br/>KSA gcs-reader"]
        O["Pod other<br/>KSA default"]
    end

    MD["Metadata server<br/>/service-accounts/default/email"]
    R["gcloud storage ls / cat"]
    W["gcloud storage cp"]
    L["gcloud storage ls"]

    T -->|Test 1| MD --> OK1["✅ PROJECT_ID.svc.id.goog"]
    T -->|Test 2| R --> OK2["✅ hello from workload identity"]
    T -->|Test 3| W --> NO1["⛔ 403 storage.objects.create"]
    O -->|Test 4| L --> NO2["⛔ 403 storage.objects.list"]
```

| # | Test | Expected | Proves |
| --- | --- | --- | --- |
| 1 | `curl` the metadata server for the default SA email | `<PROJECT_ID>.svc.id.goog` | The pod uses Workload Identity, not the node's service account |
| 2 | `gcloud storage ls` and `cat hello.txt` | File contents | The KSA's grant works |
| 3 | `gcloud storage cp` a file into the bucket | `403 … storage.objects.create` | The role is read-only |
| 4 | Same `ls` from a pod running as KSA `default` | `403 … storage.objects.list` | Access is scoped to exactly one KSA |

---

## Optional: GSA impersonation variant

Use this when an API doesn't accept federated principals, or when you want one Google service account (GSA) shared with non-GKE workloads. It adds a GSA in the middle, needs **two** IAM bindings plus a KSA annotation.

```mermaid
flowchart LR
    subgraph Direct["Direct access (main tutorial)"]
        direction LR
        K1["KSA<br/>wi-demo/gcs-reader"] -->|"objectViewer<br/>(1 binding)"| B1[("Bucket")]
    end

    subgraph Imp["GSA impersonation (variant)"]
        direction LR
        K2["KSA<br/>wi-demo/gcs-reader<br/>annotation:<br/>iam.gke.io/gcp-service-account"] -->|"workloadIdentityUser<br/>(binding ON the GSA)"| G["GSA<br/>wi-demo-gsa@…"]
        G -->|"objectViewer<br/>(binding on bucket)"| B2[("Bucket")]
    end

    Direct ~~~ Imp
```

```mermaid
sequenceDiagram
    autonumber
    participant App as Pod (KSA gcs-reader)
    participant MDS as GKE metadata server
    participant STS as Google STS
    participant IC as IAM Credentials API
    participant GCS as Cloud Storage

    App->>MDS: GET token
    MDS->>STS: Exchange KSA JWT
    STS-->>MDS: Federated token
    MDS->>IC: generateAccessToken for wi-demo-gsa@…<br/>(needs roles/iam.workloadIdentityUser)
    IC-->>MDS: GSA access token
    MDS-->>App: access_token (acts as GSA)
    App->>GCS: Read object as wi-demo-gsa@…
```

| | Direct access | GSA impersonation |
| --- | --- | --- |
| IAM bindings | 1 (bucket → KSA) | 2 (bucket → GSA, GSA → KSA) |
| KSA annotation | None | `iam.gke.io/gcp-service-account` |
| Test 1 returns | `<PROJECT_ID>.svc.id.goog` | `wi-demo-gsa@<PROJECT_ID>.iam.gserviceaccount.com` |
| Extra API | — | `iamcredentials.googleapis.com` |
| When to use | Default choice | API needs a real GSA, or the GSA is shared outside GKE |

---

## Scoping the grant

The tutorial grants the narrowest scope: one KSA on one bucket. You can widen it by changing the member or the resource:

```mermaid
flowchart TB
    subgraph Who["Who (member)"]
        W1["principal://…/subject/ns/NS/sa/KSA<br/><i>one KSA</i>"]
        W2["principalSet://…/namespace/NS<br/><i>every KSA in a namespace</i>"]
    end
    subgraph Where["Where (resource)"]
        R1["gcloud storage buckets add-iam-policy-binding<br/><i>one bucket</i>"]
        R2["gcloud projects add-iam-policy-binding<br/><i>every bucket in the project</i>"]
        R3["Bucket in another project<br/><i>member still uses the cluster project's number + ID</i>"]
    end
    W1 --- R1
    W1 -.- R2
    W2 -.- R1
    W1 -.- R3
```

---

## Prerequisites

- A GCP project where you have **Owner**, or **Kubernetes Engine Admin + Storage Admin + Project IAM Admin**.
- `gcloud` and `kubectl` (`gcloud components install kubectl`), or use Cloud Shell.
- Billing enabled. The cluster costs money while it runs, so **do the cleanup**.
- A shell: bash/zsh on Linux/macOS, or PowerShell on Windows.

---

## Quick start

The full guide explains each command and its check. This is the short version.

<details>
<summary><b>Linux / macOS (bash)</b></summary>

```bash
export PROJECT_ID=$(gcloud config get-value project)
export PROJECT_NUMBER=$(gcloud projects describe $PROJECT_ID --format='value(projectNumber)')
export REGION=europe-west2 CLUSTER=wi-demo NAMESPACE=wi-demo KSA=gcs-reader
export BUCKET=${PROJECT_ID}-wi-demo

gcloud services enable container.googleapis.com storage.googleapis.com iamcredentials.googleapis.com
gcloud container clusters create-auto $CLUSTER --region=$REGION
gcloud container clusters get-credentials $CLUSTER --region=$REGION

gcloud storage buckets create gs://$BUCKET --location=$REGION --uniform-bucket-level-access
echo "hello from workload identity" > hello.txt
gcloud storage cp hello.txt gs://$BUCKET/

kubectl create namespace $NAMESPACE
kubectl create serviceaccount $KSA -n $NAMESPACE

export MEMBER="principal://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${PROJECT_ID}.svc.id.goog/subject/ns/${NAMESPACE}/sa/${KSA}"
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --role=roles/storage.objectViewer --member="$MEMBER"

kubectl run gcs-test -n $NAMESPACE --image=google/cloud-sdk:slim \
  --overrides="{\"spec\":{\"serviceAccountName\":\"$KSA\"}}" -- sleep infinity
kubectl wait --for=condition=Ready pod/gcs-test -n $NAMESPACE --timeout=300s
kubectl exec -n $NAMESPACE gcs-test -- gcloud storage cat gs://$BUCKET/hello.txt
```

</details>

<details>
<summary><b>Windows (PowerShell)</b></summary>

```powershell
$env:PROJECT_ID     = (gcloud config get-value project)
$env:PROJECT_NUMBER = (gcloud projects describe $env:PROJECT_ID --format="value(projectNumber)")
$env:REGION = "europe-west2"; $env:CLUSTER = "wi-demo"; $env:NAMESPACE = "wi-demo"; $env:KSA = "gcs-reader"
$env:BUCKET = "$($env:PROJECT_ID)-wi-demo"

gcloud services enable container.googleapis.com storage.googleapis.com iamcredentials.googleapis.com
gcloud container clusters create-auto $env:CLUSTER --region=$env:REGION
gcloud container clusters get-credentials $env:CLUSTER --region=$env:REGION

gcloud storage buckets create "gs://$($env:BUCKET)" --location=$env:REGION --uniform-bucket-level-access
"hello from workload identity" | Out-File -Encoding ascii hello.txt
gcloud storage cp hello.txt "gs://$($env:BUCKET)/"

kubectl create namespace $env:NAMESPACE
kubectl create serviceaccount $env:KSA -n $env:NAMESPACE

$env:MEMBER = "principal://iam.googleapis.com/projects/$($env:PROJECT_NUMBER)/locations/global/workloadIdentityPools/$($env:PROJECT_ID).svc.id.goog/subject/ns/$($env:NAMESPACE)/sa/$($env:KSA)"
gcloud storage buckets add-iam-policy-binding "gs://$($env:BUCKET)" --role=roles/storage.objectViewer --member="$env:MEMBER"

@"
apiVersion: v1
kind: Pod
metadata: { name: gcs-test, namespace: $($env:NAMESPACE) }
spec:
  serviceAccountName: $($env:KSA)
  containers:
  - { name: sdk, image: "google/cloud-sdk:slim", command: ["sleep", "infinity"] }
"@ | kubectl apply -f -
kubectl wait --for=condition=Ready pod/gcs-test -n $env:NAMESPACE --timeout=300s
kubectl exec -n $env:NAMESPACE gcs-test -- gcloud storage cat "gs://$($env:BUCKET)/hello.txt"
```

</details>

Then run Tests 1–4 from [Step 6 of the guide](doc/GKE%20Workload%20Identity%20Pod%20access%20to%20a%20GCS%20bucket.md#step-6-deploy-a-test-pod-and-verify-access).

---

## Troubleshooting

```mermaid
flowchart TD
    A{"Test 1 returns…"} -->|"…-compute@developer<br/>.gserviceaccount.com"| F1["Node pool not using GKE metadata server<br/>→ node-pools update --workload-metadata=GKE_METADATA<br/>or add nodeSelector (Standard)"]
    A -->|"PROJECT_ID.svc.id.goog"| B{"Test 2 gets 403?"}
    B -->|"No"| OK["✅ Working"]
    B -->|"Yes, just granted"| F2["IAM propagation<br/>→ wait up to ~7 min, retry"]
    B -->|"Yes, persists"| F3["MEMBER typo: number vs ID,<br/>namespace or KSA name<br/>→ compare echo MEMBER with get-iam-policy"]
    A -->|"GSA email (variant)<br/>but 403 / token error"| F4["Check annotation, recreate pod,<br/>re-run workloadIdentityUser binding,<br/>enable iamcredentials API"]
```

The guide's [Troubleshooting](doc/GKE%20Workload%20Identity%20Pod%20access%20to%20a%20GCS%20bucket.md#troubleshooting) table has the full list, including Windows-specific notes.

---

## Cleanup

Deleting the cluster stops the charges.

```bash
# Linux / macOS
gcloud container clusters delete $CLUSTER --region=$REGION --quiet
gcloud storage rm -r gs://$BUCKET
gcloud iam service-accounts delete wi-demo-gsa@${PROJECT_ID}.iam.gserviceaccount.com --quiet  # if you did the variant
rm hello.txt
```

```powershell
# Windows
gcloud container clusters delete $env:CLUSTER --region=$env:REGION --quiet
gcloud storage rm -r "gs://$($env:BUCKET)"
gcloud iam service-accounts delete "wi-demo-gsa@$($env:PROJECT_ID).iam.gserviceaccount.com" --quiet  # if you did the variant
Remove-Item hello.txt
```

---

## Repository layout

```text
.
├── README.md                                              ← this file (overview + diagrams)
├── doc/
│   └── GKE Workload Identity Pod access to a GCS bucket.md   ← full step-by-step guide (bash + PowerShell)
├── project/
│   └── project_id.md                                      ← project notes
└── hello.txt                                              ← test object uploaded to the bucket
```

## References

- [Authenticate to Google Cloud APIs from GKE workloads](https://cloud.google.com/kubernetes-engine/docs/how-to/workload-identity)
- [About Workload Identity Federation for GKE](https://cloud.google.com/kubernetes-engine/docs/concepts/workload-identity)
- [Cloud Storage IAM roles](https://cloud.google.com/storage/docs/access-control/iam-roles)
