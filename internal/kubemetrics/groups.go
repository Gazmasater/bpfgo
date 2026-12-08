package kubemetrics

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"sort"
	"strings"
	"time"

	"bpfgo/internal/groupdetector"
)

// Match the controller revision, declared container configuration, and actual
// image IDs. Ignore per-Pod service-account volume names injected by Kubernetes.
// Only the hash is exposed; container environment contents are never exported.
func replicaSignature(p Pod) string {
	owner := ""
	for _, ref := range p.Metadata.OwnerReferences {
		if ref.Controller {
			owner = ref.Kind + ":" + ref.UID
		}
	}
	if owner == "" || len(p.Spec.Containers) == 0 || len(p.Status.ContainerStatuses) != len(p.Spec.Containers) {
		return ""
	}
	containers := []map[string]any{}
	for _, raw := range p.Spec.Containers {
		var container map[string]any
		if json.Unmarshal(raw, &container) != nil {
			return ""
		}
		// Token projection volume names vary across otherwise identical Pods.
		if mounts, ok := container["volumeMounts"].([]any); ok {
			for _, v := range mounts {
				if mount, ok := v.(map[string]any); ok {
					if name, ok := mount["name"].(string); ok && strings.HasPrefix(name, "kube-api-access-") {
						mount["name"] = "kube-api-access"
					}
				}
			}
		}
		containers = append(containers, container)
	}
	images := []string{}
	for _, c := range p.Status.ContainerStatuses {
		if c.ImageID == "" {
			return ""
		}
		images = append(images, c.Name+":"+c.ImageID)
	}
	sort.Strings(images)
	data, _ := json.Marshal([]any{owner, p.Metadata.Labels["pod-template-hash"], containers, images})
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

func (m *Metadata) GroupInventory() groupdetector.Inventory {
	m.mu.RLock()
	defer m.mu.RUnlock()
	result := groupdetector.Inventory{}
	mapped := map[string]bool{}
	for _, uid := range m.snapshot.Cgroups {
		mapped[uid] = true
	}
	for uid, pod := range m.snapshot.PodSpecs {
		if pod.Status.Phase != "Running" || pod.Metadata.DeletionTimestamp != nil {
			continue
		}
		id := m.snapshot.Pods[uid]
		result.Members = append(result.Members, groupdetector.Member{Pod: id.Pod, UID: uid, Namespace: id.Namespace, Node: id.Node, NodeUID: id.NodeUID, Signature: replicaSignature(pod), Labels: pod.Metadata.Labels, Mapped: mapped[uid]})
	}
	for _, s := range m.snapshot.Services {
		service := groupdetector.Service{Name: s.Metadata.Name, Namespace: s.Metadata.Namespace, UID: s.Metadata.UID, InboundPods: map[string]bool{}}
		for endpoint, memberships := range m.snapshot.Membership {
			if len(memberships) == 1 && memberships[0].UID == service.UID {
				uid, _, _ := strings.Cut(endpoint, ":")
				service.InboundPods[uid] = true
			}
		}
		result.Services = append(result.Services, service)
	}
	return result
}

func (m *Monitor) ConfigureGroups(config groupdetector.Config) error {
	engine, err := groupdetector.New(config)
	if err != nil {
		return err
	}
	m.detector = engine
	engine.UpdateInventory(m.metadata.GroupInventory(), time.Now())
	return nil
}
func (m *Monitor) updateDetector(now time.Time) {
	if m.detector == nil {
		return
	}
	m.detector.UpdateInventory(m.metadata.GroupInventory(), now)
	loss := m.perfLost.Load() + m.outputErrors.Load() + m.trackingErrors.Load() + m.queueDropped.Load() + m.seriesDropped.Load() + m.metadataErrors.Load()
	m.detector.Tick(now, m.Ready(), loss)
}
func (m *Monitor) GroupsJSON(w http.ResponseWriter, r *http.Request) {
	if m.detector == nil {
		http.Error(w, "group detector disabled; configure -groupsConfig", http.StatusNotFound)
		return
	}
	m.detector.JSON(w, r)
}
