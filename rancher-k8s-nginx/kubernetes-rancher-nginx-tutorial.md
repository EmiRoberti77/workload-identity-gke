# Kubernetes Fundamentals — Rancher Desktop and NGINX

A hands-on Windows CMD lab covering contexts, namespaces, pods, deployments, ReplicaSets, self-healing, services, networking, scaling and declarative YAML.

## 1. Prerequisites

- Windows with Rancher Desktop running and Kubernetes enabled.
- `kubectl` available in Command Prompt (CMD).
- Internet access to pull the NGINX container image.
- A local test cluster. Do not run destructive lab commands against production.

The original lab used a K3s node named `ai-rocky`, the `rancher-desktop` context and the `default` namespace. Generated pod names, IP addresses and versions will differ on your machine.

## 2. Architecture

```mermaid
flowchart TD
    CLI[Windows kubectl] --> API[Kubernetes API server]
    API --> D[Deployment: my-nginx]
    D --> RS[ReplicaSet]
    RS --> P1[NGINX Pod 1]
    RS --> P2[NGINX Pod 2]
    RS --> P3[NGINX Pod 3]
    S[ClusterIP Service] --> P1
    S --> P2
    S --> P3
```

| Resource | Responsibility |
|---|---|
| Cluster | Complete Kubernetes environment |
| Control plane | Manages cluster state and scheduling |
| Node | Machine that runs workloads |
| Namespace | Logical scope for resources and policies |
| Deployment | Manages application desired state and updates |
| ReplicaSet | Maintains the desired number of pods |
| Pod | Smallest deployable workload unit |
| Container | Runs the application |
| Service | Stable network endpoint for selected pods |

## 3. Lab 1 — Select the correct cluster

```cmd
kubectl config get-contexts
kubectl config use-context rancher-desktop
kubectl config current-context
kubectl config set-context --current --namespace=default
```

Expected current context: `rancher-desktop`. The original GKE context was `gke_dev-stg-487708_europe-west2_wi-demo`. A context combines a cluster, user identity and optional default namespace. Switching contexts does not delete either cluster.

**Safety:** verify your context before modifying resources.

## 4. Lab 2 — Inspect nodes

```cmd
kubectl get nodes
kubectl get nodes -o wide
kubectl describe node ai-rocky
```

Example:

```text
NAME       STATUS   ROLES           AGE   VERSION
ai-rocky   Ready    control-plane   17m   v1.37.2+k3s1
```

Replace `ai-rocky` with your actual node name if different. This single-node cluster hosts both control-plane and application workloads.

## 5. Lab 3 — Create a kubectl shortcut

In Windows CMD:

```cmd
doskey k=kubectl $*
k get nodes
```

The shortcut lasts for the current CMD session. In PowerShell, use `Set-Alias k kubectl` instead. All commands below use `k`; substitute `kubectl` if necessary.

## 6. Lab 4 — Explore namespaces

```cmd
k get namespaces
k get pods -n default
k get pods -A
k get pods -n kube-system
```

| Namespace | Purpose |
|---|---|
| default | Default application namespace |
| kube-system | System components |
| kube-public | Publicly readable cluster information |
| kube-node-lease | Node heartbeat leases |

Namespaces are logical scopes, not separate nodes or networks. Network isolation requires appropriate network policies.

## 7. Lab 5 — Create and troubleshoot a standalone pod

```cmd
k run nginx --image=nginx
k get pods
k wait --for=condition=Ready pod/nginx --timeout=120s
k describe pod nginx
k logs nginx
k exec -it nginx -- sh
```

Inside the container:

```sh
hostname
cat /etc/os-release
exit
```

Expected pod status: `1/1 Running`.

### Original error: ImagePullBackOff

The original command used `--image=ngnix`, a misspelling of `nginx`. Kubernetes accepted the pod definition but could not pull the intended image. To reproduce this failure after deleting the working pod:

```cmd
k delete pod nginx
k run nginx --image=ngnix
k get pods
k describe pod nginx
k get events --sort-by=.metadata.creationTimestamp
```

Correct it:

```cmd
k delete pod nginx
k run nginx --image=nginx
k wait --for=condition=Ready pod/nginx --timeout=120s
k delete pod nginx
```

The pod is named `nginx`, even if its image is misspelled. A standalone pod is not automatically recreated when deleted.

## 8. Lab 6 — Create a deployment

```cmd
k create deployment my-nginx --image=nginx
k get deployments
k get rs
k get pods
k rollout status deployment/my-nginx --timeout=120s
```

Example ready deployment:

```text
NAME       READY   UP-TO-DATE   AVAILABLE
my-nginx   1/1     1            1
```

The deployment controller manages a ReplicaSet, which creates pods. The scheduler assigns pods to nodes and the kubelet ensures containers run.

Example pod name: `my-nginx-56d6f5dd87-h9pvs` (deployment name, template hash, generated suffix).

| Capability | Standalone pod | Deployment |
|---|---|---|
| Runs containers | Yes | Yes |
| Recreates deleted pods | No | Yes |
| Manages replicas | No | Yes |
| Rolling updates and rollback | No | Yes |

Delete the deployment and verify its managed resources are removed:

```cmd
k delete deployment my-nginx
k get deployments
k get pods
k get rs
```

## 9. Lab 7 — Create three replicas

```cmd
k create deployment my-nginx --image=nginx --replicas=3
k rollout status deployment/my-nginx --timeout=120s
k get pods
k get rs
```

The desired state is now three NGINX pods. Each has its own lifecycle and IP address.

## 10. Lab 8 — Demonstrate self-healing

```cmd
k get pods
```

Copy one actual pod name and substitute it for `POD_NAME`:

```cmd
k delete pod POD_NAME
k get pods
```

In another CMD window, use `kubectl get pods -w` to watch changes live. Stop the watch using Ctrl+C.

```mermaid
flowchart LR
    A[Desired replicas: 3] --> B[ReplicaSet controller]
    B --> C{Actual replicas match?}
    C -->|No: pod deleted| D[Create replacement pod]
    D --> C
    C -->|Yes| E[Continue monitoring]
    E --> B
```

In the original lab, deleting a pod ending in `qv96q` resulted in a replacement ending in `t5l2x`. This illustrates the reconciliation loop: controllers continuously attempt to make actual state match desired state.

## 11. Lab 9 — Explore pod networking

```cmd
k get pods -o wide
```

Original example:

| Pod suffix | IP | Node |
|---|---|---|
| t5l2x | 10.42.0.15 | ai-rocky |
| v9zf6 | 10.42.0.13 | ai-rocky |
| xnnjl | 10.42.0.14 | ai-rocky |

Delete a pod using its current name and run `k get pods -o wide` again. In the original lab, the replacement `hcv8f` received IP `10.42.0.16`. Pod IPs are ephemeral, which is why applications generally communicate via Services instead.

## 12. Lab 10 — Expose the deployment with a Service

```cmd
k expose deployment my-nginx --port=80
k get svc my-nginx
k describe svc my-nginx
k get pods --show-labels
k get svc my-nginx -o yaml
k get endpointslices -l kubernetes.io/service-name=my-nginx
```

Original output:

```text
NAME       TYPE        CLUSTER-IP    EXTERNAL-IP   PORT(S)
my-nginx   ClusterIP   10.43.91.20   <none>        80/TCP
```

The Service selects matching pods using labels such as `app: my-nginx`. It provides a stable cluster IP and DNS name while backend pod addresses change.

| Type | Purpose |
|---|---|
| ClusterIP | Internal cluster access |
| NodePort | Exposes a port on cluster nodes |
| LoadBalancer | Requests a load balancer from supported infrastructure |
| ExternalName | Maps the service name to an external DNS name |

Inside the cluster, clients can use `http://my-nginx.default.svc.cluster.local` (assuming the default DNS domain).

## 13. Lab 11 — Access NGINX from Windows

```cmd
k port-forward svc/my-nginx 7070:80
```

Expected output:

```text
Forwarding from 127.0.0.1:7070 -> 80
Forwarding from [::1]:7070 -> 80
```

Open [http://localhost:7070](http://localhost:7070) or run `curl.exe http://localhost:7070` in another CMD window. The NGINX welcome page should appear.

```mermaid
flowchart LR
    B[Browser localhost:7070] --> K[kubectl port-forward]
    K --> A[API server and kubelet]
    A --> P[Selected NGINX pod:80]
```

Port forwarding selects a backend pod; it does not test normal Service load balancing. Keep the terminal running while testing. Press Ctrl+C to stop.

## 14. Lab 12 — Scale up and down

```cmd
k scale deployment my-nginx --replicas=15
k get pods -w
```

Stop the watch with Ctrl+C, then verify:

```cmd
k rollout status deployment/my-nginx --timeout=120s
k get deployments
k get rs
```

The target is `15/15` ready replicas, subject to available resources and successful container startup.

The original command included `--image=nginx`, which is invalid for `kubectl scale`. Scaling changes replica count, not the image.

To change an image, use a separate command such as `k set image deployment/my-nginx nginx=nginx:alpine` (optional; this triggers a rollout).

Scale back down:

```cmd
k scale deployment my-nginx --replicas=1
k get deployments
k get pods
```

Horizontal scaling changes pod count. Vertical scaling changes CPU and memory resources per pod. Kubernetes also supports automatic horizontal scaling with HPA.

## 15. Lab 13 — Troubleshooting

The original scaling exercise showed one `ErrImagePull` and later listed only 12 pods. It did not establish that all 15 replicas became ready. The precise cause is unknown without events and controller status.

```cmd
k get deployment my-nginx
k describe deployment my-nginx
k get rs
k get pods -o wide
k describe pod POD_NAME
k logs POD_NAME
k logs POD_NAME --previous
k get events --sort-by=.metadata.creationTimestamp
```

Use `--previous` only when a previous container instance exists. Substitute a currently existing pod name.

| Status | Investigation |
|---|---|
| Pending | Scheduling, capacity, resource requests |
| ContainerCreating | Image pulls, volumes, runtime setup |
| ErrImagePull | Image spelling, registry, credentials or connectivity |
| ImagePullBackOff | Repeated image pull failure with retry backoff |
| CrashLoopBackOff | Application logs and startup configuration |
| OOMKilled | Container memory consumption and limits |
| Running but inaccessible | Service selector, EndpointSlices, ports and readiness |

## 16. Lab 14 — Declarative YAML

Create `deployment.yaml`:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: my-nginx
  namespace: default
spec:
  replicas: 3
  selector:
    matchLabels:
      app: my-nginx
  template:
    metadata:
      labels:
        app: my-nginx
    spec:
      containers:
        - name: nginx
          image: nginx
          ports:
            - containerPort: 80
          resources:
            requests:
              cpu: "100m"
              memory: "64Mi"
            limits:
              cpu: "200m"
              memory: "128Mi"
```

Create `service.yaml`:

```yaml
apiVersion: v1
kind: Service
metadata:
  name: my-nginx
  namespace: default
spec:
  type: ClusterIP
  selector:
    app: my-nginx
  ports:
    - protocol: TCP
      port: 80
      targetPort: 80
```

Remove the earlier lab resources and apply the manifests:

```cmd
k config current-context
k delete service my-nginx --ignore-not-found
k delete deployment my-nginx --ignore-not-found
k apply -f deployment.yaml
k apply -f service.yaml
k rollout status deployment/my-nginx --timeout=120s
k get pods
k get svc
```

Change `replicas: 3` to `replicas: 5` in `deployment.yaml`, then run:

```cmd
k apply -f deployment.yaml
k get deployments
```

This demonstrates declarative desired state and the basis of GitOps. Resource requests guide scheduling; limits constrain resource consumption. For production, pin image versions or digests, add readiness/liveness probes and appropriate security controls.

## 17. Lab 15 — Cleanup

Stop port forwarding with Ctrl+C. Confirm you are on the local cluster before deleting the lab resources.

```cmd
k config current-context
k delete service my-nginx --ignore-not-found
k delete deployment my-nginx --ignore-not-found
k delete pod nginx --ignore-not-found
k get pods
k get deployments
k get rs
k get svc
```

The built-in `kubernetes` service should remain.

## 18. Command cheat sheet

| Command | Purpose |
|---|---|
| `k config get-contexts` | List contexts |
| `k config current-context` | Verify active context |
| `k get nodes` | List nodes |
| `k get ns` | List namespaces |
| `k get pods -A` | List pods across namespaces |
| `k get pods -o wide` | Show pod IPs and nodes |
| `k get pods -w` | Watch pod changes |
| `k get deploy` | List deployments |
| `k get rs` | List ReplicaSets |
| `k get svc` | List Services |
| `k describe pod POD_NAME` | Inspect a pod |
| `k logs POD_NAME` | Read logs |
| `k get events` | Inspect events |
| `k apply -f deployment.yaml` | Apply desired state |
| `k rollout status deployment/my-nginx` | Monitor rollout |

## 19. Learning checklist

- [ ] Switch contexts safely
- [ ] Understand nodes and namespaces
- [ ] Create and troubleshoot a standalone pod
- [ ] Create a deployment and inspect its ReplicaSet
- [ ] Demonstrate self-healing
- [ ] Observe changing pod IP addresses
- [ ] Create a ClusterIP Service and inspect selectors
- [ ] Access NGINX using port forwarding
- [ ] Scale up and down
- [ ] Apply declarative YAML
- [ ] Clean up lab resources

## 20. Next learning modules

1. ConfigMaps, Secrets, health probes and resource management.
2. CoreDNS, NodePort, LoadBalancer, Ingress, Gateway API and NetworkPolicies.
3. PersistentVolumes, PVCs, StorageClasses and GCP Filestore.
4. RBAC, service accounts and GKE Workload Identity Federation.
5. Rolling updates, rollback and deployment strategies.
6. HPA, node pools, affinity, taints and disruption budgets.
7. Observability: metrics, logs and tracing.
8. Enterprise GKE architecture, IAM, private networking and security.
9. Helm, Kustomize, CI/CD and GitOps.

## Further reading

- [Kubernetes documentation](https://kubernetes.io/docs/)
- [Rancher Desktop documentation](https://docs.rancherdesktop.io/)
- [GKE documentation](https://cloud.google.com/kubernetes-engine/docs)

**Key takeaway:** Kubernetes is a desired-state orchestration platform. Its controllers continuously reconcile actual state with the state you declare.
