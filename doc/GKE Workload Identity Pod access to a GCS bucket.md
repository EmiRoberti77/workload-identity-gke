# GKE Workload Identity: Pod access to a GCS bucket

Nov 28, 2026 · @Emi Roberti

## What you'll build

A pod running as Kubernetes ServiceAccount `wi-demo/gcs-reader` reads objects from a GCS bucket with no JSON keys. IAM is granted directly to the KSA principal (Workload Identity Federation for GKE, direct access). It takes about 20 minutes, most of it waiting for the cluster.

You will prove three things:

1. The pod can list and read the bucket.
2. The pod cannot write to it (read-only role).
3. A pod using a different KSA gets 403.

**Prerequisites**

- A GCP project where you have Owner, or Kubernetes Engine Admin + Storage Admin + Project IAM Admin.
- `gcloud` and `kubectl` installed (`gcloud components install kubectl`), or just use Cloud Shell.
- Billing enabled. The cluster costs money while it runs, so do the cleanup step at the end.

**Shells.** Every step has two versions:

- **Linux / macOS** — bash or zsh (also Cloud Shell).
- **Windows** — PowerShell. Variables live in `$env:` and long commands wrap with a backtick (`` ` ``).

Use the same shell for the whole guide, because later steps rely on the variables from Step 1.

## Step 1: Set variables and enable APIs

Change `REGION` if you don't want London.

**Linux / macOS**

```bash
export PROJECT_ID=$(gcloud config get-value project)
export PROJECT_NUMBER=$(gcloud projects describe $PROJECT_ID --format='value(projectNumber)')
export REGION=europe-west2
export CLUSTER=wi-demo
export BUCKET=${PROJECT_ID}-wi-demo
export NAMESPACE=wi-demo
export KSA=gcs-reader

gcloud services enable container.googleapis.com storage.googleapis.com iamcredentials.googleapis.com
```

**Windows (PowerShell)**

```powershell
$env:PROJECT_ID     = (gcloud config get-value project)
$env:PROJECT_NUMBER = (gcloud projects describe $env:PROJECT_ID --format="value(projectNumber)")
$env:REGION         = "europe-west2"
$env:CLUSTER        = "wi-demo"
$env:BUCKET         = "$($env:PROJECT_ID)-wi-demo"
$env:NAMESPACE      = "wi-demo"
$env:KSA            = "gcs-reader"

gcloud services enable container.googleapis.com storage.googleapis.com iamcredentials.googleapis.com
```

Check: this prints an ID and a numeric project number. You need both, because the principal string in Step 5 uses the number *and* the ID.

```bash
# Linux / macOS
echo $PROJECT_ID $PROJECT_NUMBER
```

```powershell
# Windows
echo $env:PROJECT_ID $env:PROJECT_NUMBER
```

## Step 2: Create a GKE cluster with Workload Identity

Autopilot is the simplest option, because Workload Identity is always on. Creation takes about 5–10 minutes.

**Linux / macOS**

```bash
gcloud container clusters create-auto $CLUSTER --region=$REGION
gcloud container clusters get-credentials $CLUSTER --region=$REGION
```

**Windows (PowerShell)**

```powershell
gcloud container clusters create-auto $env:CLUSTER --region=$env:REGION
gcloud container clusters get-credentials $env:CLUSTER --region=$env:REGION
```

**Standard cluster instead?** Set the workload pool when you create it. Node pools created with the cluster get the GKE metadata server automatically.

```bash
# Linux / macOS
gcloud container clusters create $CLUSTER \
  --zone=${REGION}-a --num-nodes=1 \
  --workload-pool=${PROJECT_ID}.svc.id.goog
```

```powershell
# Windows
gcloud container clusters create $env:CLUSTER `
  --zone="$($env:REGION)-a" --num-nodes=1 `
  --workload-pool="$($env:PROJECT_ID).svc.id.goog"
```

**Existing Standard cluster?** Enable it on the cluster, then on each node pool. The node pool update recreates its nodes.

```bash
# Linux / macOS
gcloud container clusters update $CLUSTER --zone=${REGION}-a \
  --workload-pool=${PROJECT_ID}.svc.id.goog

gcloud container node-pools update default-pool --cluster=$CLUSTER --zone=${REGION}-a \
  --workload-metadata=GKE_METADATA
```

```powershell
# Windows
gcloud container clusters update $env:CLUSTER --zone="$($env:REGION)-a" `
  --workload-pool="$($env:PROJECT_ID).svc.id.goog"

gcloud container node-pools update default-pool --cluster=$env:CLUSTER --zone="$($env:REGION)-a" `
  --workload-metadata=GKE_METADATA
```

Check: this prints `<PROJECT_ID>.svc.id.goog`. Use `--zone` instead of `--region` for a zonal cluster.

```bash
# Linux / macOS
gcloud container clusters describe $CLUSTER --region=$REGION \
  --format='value(workloadIdentityConfig.workloadPool)'
```

```powershell
# Windows
gcloud container clusters describe $env:CLUSTER --region=$env:REGION `
  --format="value(workloadIdentityConfig.workloadPool)"
```

## Step 3: Create a bucket and a test object

Uniform bucket-level access means only IAM controls access, with no per-object ACLs.

**Linux / macOS**

```bash
gcloud storage buckets create gs://$BUCKET \
  --location=$REGION --uniform-bucket-level-access

echo "hello from workload identity" > hello.txt
gcloud storage cp hello.txt gs://$BUCKET/
```

**Windows (PowerShell)**

```powershell
gcloud storage buckets create "gs://$($env:BUCKET)" `
  --location=$env:REGION --uniform-bucket-level-access

# ASCII avoids the UTF-16 default of Windows PowerShell 5.1
"hello from workload identity" | Out-File -Encoding ascii hello.txt
gcloud storage cp hello.txt "gs://$($env:BUCKET)/"
```

Check: the listing shows `hello.txt`.

```bash
# Linux / macOS
gcloud storage ls gs://$BUCKET
```

```powershell
# Windows
gcloud storage ls "gs://$($env:BUCKET)"
```

## Step 4: Create the namespace and Kubernetes ServiceAccount

The namespace and KSA name together *are* the identity Google IAM sees. In this project's pool it is `ns/wi-demo/sa/gcs-reader`.

**Linux / macOS**

```bash
kubectl create namespace $NAMESPACE
kubectl create serviceaccount $KSA -n $NAMESPACE
```

**Windows (PowerShell)**

```powershell
kubectl create namespace $env:NAMESPACE
kubectl create serviceaccount $env:KSA -n $env:NAMESPACE
```

No annotation is needed for direct access. The annotation only matters for the impersonation variant at the end.

## Step 5: Grant the KSA read access to the bucket

This is the only IAM binding in the direct-access approach. It is set on the bucket (resource level), so the KSA can read this bucket and nothing else in the project.

**Linux / macOS**

```bash
export MEMBER="principal://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${PROJECT_ID}.svc.id.goog/subject/ns/${NAMESPACE}/sa/${KSA}"

gcloud storage buckets add-iam-policy-binding gs://$BUCKET \
  --role=roles/storage.objectViewer \
  --member="$MEMBER"
```

**Windows (PowerShell)**

```powershell
$env:MEMBER = "principal://iam.googleapis.com/projects/$($env:PROJECT_NUMBER)/locations/global/workloadIdentityPools/$($env:PROJECT_ID).svc.id.goog/subject/ns/$($env:NAMESPACE)/sa/$($env:KSA)"

gcloud storage buckets add-iam-policy-binding "gs://$($env:BUCKET)" `
  --role=roles/storage.objectViewer `
  --member="$env:MEMBER"
```

Check: the policy now lists your `principal://` member under `roles/storage.objectViewer`.

```bash
# Linux / macOS
gcloud storage buckets get-iam-policy gs://$BUCKET
```

```powershell
# Windows
gcloud storage buckets get-iam-policy "gs://$($env:BUCKET)"
```

The same binding can be made at other scopes:

| To grant… | Linux / macOS | Windows (PowerShell) |
| --- | --- | --- |
| Every KSA in the namespace | `--member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${PROJECT_ID}.svc.id.goog/namespace/${NAMESPACE}"` | `--member="principalSet://iam.googleapis.com/projects/$($env:PROJECT_NUMBER)/locations/global/workloadIdentityPools/$($env:PROJECT_ID).svc.id.goog/namespace/$($env:NAMESPACE)"` |
| Every bucket in the project | `gcloud projects add-iam-policy-binding $PROJECT_ID --role=roles/storage.objectViewer --member="$MEMBER"` | `gcloud projects add-iam-policy-binding $env:PROJECT_ID --role=roles/storage.objectViewer --member="$env:MEMBER"` |
| A bucket in another project | Run the same bucket command against that bucket | Same |

For a bucket in another project, keep *this* project's number and ID in `MEMBER`, because the pool belongs to the cluster's project.

IAM changes usually take effect within a minute, but can take up to about 7 minutes.

## Step 6: Deploy a test pod and verify access

The pod runs as `gcs-reader` and uses the Google Cloud SDK image, so `gcloud` is available inside it.

**Linux / macOS**

```bash
cat <<EOF | kubectl apply -f -
apiVersion: v1
kind: Pod
metadata:
  name: gcs-test
  namespace: ${NAMESPACE}
spec:
  serviceAccountName: ${KSA}
  # Standard clusters only: schedule onto WI-enabled nodes
  # nodeSelector:
  #   iam.gke.io/gke-metadata-server-enabled: "true"
  containers:
  - name: sdk
    image: google/cloud-sdk:slim
    command: ["sleep", "infinity"]
EOF

kubectl wait --for=condition=Ready pod/gcs-test -n $NAMESPACE --timeout=300s
```

**Windows (PowerShell)**

The closing `"@` must start at the beginning of its line.

```powershell
@"
apiVersion: v1
kind: Pod
metadata:
  name: gcs-test
  namespace: $($env:NAMESPACE)
spec:
  serviceAccountName: $($env:KSA)
  # Standard clusters only: schedule onto WI-enabled nodes
  # nodeSelector:
  #   iam.gke.io/gke-metadata-server-enabled: "true"
  containers:
  - name: sdk
    image: google/cloud-sdk:slim
    command: ["sleep", "infinity"]
"@ | kubectl apply -f -

kubectl wait --for=condition=Ready pod/gcs-test -n $env:NAMESPACE --timeout=300s
```

On Autopilot, the first pod can take 1–2 minutes while a node is provisioned.

**Test 1: who am I?** The metadata server should report the workload pool, not a node service account.

```bash
# Linux / macOS
kubectl exec -n $NAMESPACE gcs-test -- curl -s -H "Metadata-Flavor: Google" \
  http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/email
# expected: <PROJECT_ID>.svc.id.goog
```

```powershell
# Windows
kubectl exec -n $env:NAMESPACE gcs-test -- curl -s -H "Metadata-Flavor: Google" `
  http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/email
# expected: <PROJECT_ID>.svc.id.goog
```

**Test 2: read works.**

```bash
# Linux / macOS
kubectl exec -n $NAMESPACE gcs-test -- gcloud storage ls gs://$BUCKET
kubectl exec -n $NAMESPACE gcs-test -- gcloud storage cat gs://$BUCKET/hello.txt
# expected: hello from workload identity
```

```powershell
# Windows
kubectl exec -n $env:NAMESPACE gcs-test -- gcloud storage ls "gs://$($env:BUCKET)"
kubectl exec -n $env:NAMESPACE gcs-test -- gcloud storage cat "gs://$($env:BUCKET)/hello.txt"
# expected: hello from workload identity
```

**Test 3: write is denied.** `objectViewer` has no create permission.

```bash
# Linux / macOS
kubectl exec -n $NAMESPACE gcs-test -- sh -c 'echo x > /tmp/x && gcloud storage cp /tmp/x gs://'$BUCKET'/'
# expected: 403 ... does not have storage.objects.create access
```

```powershell
# Windows
kubectl exec -n $env:NAMESPACE gcs-test -- sh -c "echo x > /tmp/x && gcloud storage cp /tmp/x gs://$($env:BUCKET)/"
# expected: 403 ... does not have storage.objects.create access
```

**Test 4: another KSA is denied.** This pod runs as the namespace's `default` KSA, which has no binding.

```bash
# Linux / macOS
kubectl run other -n $NAMESPACE --rm -it --restart=Never \
  --image=google/cloud-sdk:slim -- gcloud storage ls gs://$BUCKET
# expected: 403 ... does not have storage.objects.list access
```

```powershell
# Windows
kubectl run other -n $env:NAMESPACE --rm -it --restart=Never `
  --image=google/cloud-sdk:slim -- gcloud storage ls "gs://$($env:BUCKET)"
# expected: 403 ... does not have storage.objects.list access
```

If all four tests behave as shown, Workload Identity is working, and access is scoped to exactly one KSA and one bucket.

## Optional: the GSA impersonation variant

Use this when an API you call doesn't accept federated principals, or when you want one Google service account (GSA) shared with non-GKE workloads. It needs two IAM bindings and a KSA annotation.

**Linux / macOS**

```bash
export GSA=wi-demo-gsa@${PROJECT_ID}.iam.gserviceaccount.com
gcloud iam service-accounts create wi-demo-gsa

# 1. The GSA gets the bucket role
gcloud storage buckets add-iam-policy-binding gs://$BUCKET \
  --role=roles/storage.objectViewer --member="serviceAccount:$GSA"

# 2. The KSA may impersonate the GSA (a binding ON the GSA)
gcloud iam service-accounts add-iam-policy-binding $GSA \
  --role=roles/iam.workloadIdentityUser \
  --member="serviceAccount:${PROJECT_ID}.svc.id.goog[${NAMESPACE}/${KSA}]"

# 3. Point the KSA at the GSA, then restart the pod
kubectl annotate serviceaccount $KSA -n $NAMESPACE \
  iam.gke.io/gcp-service-account=$GSA
kubectl delete pod gcs-test -n $NAMESPACE   # re-run the Step 6 apply
```

**Windows (PowerShell)**

```powershell
$env:GSA = "wi-demo-gsa@$($env:PROJECT_ID).iam.gserviceaccount.com"
gcloud iam service-accounts create wi-demo-gsa

# 1. The GSA gets the bucket role
gcloud storage buckets add-iam-policy-binding "gs://$($env:BUCKET)" `
  --role=roles/storage.objectViewer --member="serviceAccount:$($env:GSA)"

# 2. The KSA may impersonate the GSA (a binding ON the GSA)
gcloud iam service-accounts add-iam-policy-binding $env:GSA `
  --role=roles/iam.workloadIdentityUser `
  --member="serviceAccount:$($env:PROJECT_ID).svc.id.goog[$($env:NAMESPACE)/$($env:KSA)]"

# 3. Point the KSA at the GSA, then restart the pod
kubectl annotate serviceaccount $env:KSA -n $env:NAMESPACE `
  "iam.gke.io/gcp-service-account=$($env:GSA)"
kubectl delete pod gcs-test -n $env:NAMESPACE   # re-run the Step 6 apply
```

Check: Test 1 now returns the GSA email instead of `<PROJECT_ID>.svc.id.goog`, and Test 2 still works. To compare the two approaches cleanly, remove the direct `principal://` binding from Step 5 first.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Test 1 returns a `...-compute@developer.gserviceaccount.com` email | The node pool isn't using the GKE metadata server | `node-pools update --workload-metadata=GKE_METADATA`, or add the `nodeSelector` on Standard clusters |
| 403 right after granting | IAM propagation delay | Wait a few minutes and retry |
| 403 that persists | Typo in `MEMBER`: project number vs ID, or wrong namespace/KSA name | Print it (`echo $MEMBER` / `echo $env:MEMBER`) and compare it with `get-iam-policy` output, character for character |
| 403 in the GSA variant | Annotation missing, or the pod started before you added it | Check `kubectl get sa <KSA> -n <NAMESPACE> -o yaml`, then recreate the pod |
| `Unable to generate access token` in the GSA variant | `roles/iam.workloadIdentityUser` binding missing, or `iamcredentials` API disabled | Re-run binding 2 and the `services enable` step |
| Windows: variables are empty in a new window | `$env:` variables only last for the current PowerShell session | Re-run Step 1 (and `$env:MEMBER` / `$env:GSA`) in the new window |

## Cleanup

Deleting the cluster stops the charges. The bucket and GSA cost little, but remove them anyway.

**Linux / macOS**

```bash
gcloud container clusters delete $CLUSTER --region=$REGION --quiet
gcloud storage rm -r gs://$BUCKET
gcloud iam service-accounts delete wi-demo-gsa@${PROJECT_ID}.iam.gserviceaccount.com --quiet  # if you did the variant
rm hello.txt
```

**Windows (PowerShell)**

```powershell
gcloud container clusters delete $env:CLUSTER --region=$env:REGION --quiet
gcloud storage rm -r "gs://$($env:BUCKET)"
gcloud iam service-accounts delete "wi-demo-gsa@$($env:PROJECT_ID).iam.gserviceaccount.com" --quiet  # if you did the variant
Remove-Item hello.txt
```
