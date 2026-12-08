package kubemetrics

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"fmt"
	"io/fs"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"sync"
	"syscall"
	"time"
)

type ObjectMeta struct {
	Name              string            `json:"name"`
	Namespace         string            `json:"namespace"`
	UID               string            `json:"uid"`
	Labels            map[string]string `json:"labels"`
	DeletionTimestamp *time.Time        `json:"deletionTimestamp"`
	OwnerReferences   []struct {
		UID        string `json:"uid"`
		Kind       string `json:"kind"`
		Controller bool   `json:"controller"`
	} `json:"ownerReferences"`
}
type Pod struct {
	Metadata ObjectMeta `json:"metadata"`
	Spec     struct {
		NodeName   string            `json:"nodeName"`
		Containers []json.RawMessage `json:"containers"`
	} `json:"spec"`
	Status struct {
		Phase             string `json:"phase"`
		PodIP             string `json:"podIP"`
		ContainerStatuses []struct {
			Name    string `json:"name"`
			ImageID string `json:"imageID"`
		} `json:"containerStatuses"`
	} `json:"status"`
}
type Service struct {
	Metadata ObjectMeta `json:"metadata"`
	Spec     struct {
		ClusterIP  string   `json:"clusterIP"`
		ClusterIPs []string `json:"clusterIPs"`
		Ports      []struct {
			Port     uint16 `json:"port"`
			Protocol string `json:"protocol"`
		} `json:"ports"`
	} `json:"spec"`
}
type EndpointSlice struct {
	Metadata ObjectMeta `json:"metadata"`
	Ports    []struct {
		Port     *uint16 `json:"port"`
		Protocol *string `json:"protocol"`
	} `json:"ports"`
	Endpoints []struct {
		TargetRef *ObjectMeta `json:"targetRef"`
		Addresses []string    `json:"addresses"`
	} `json:"endpoints"`
}
type Identity struct {
	Namespace string `json:"namespace"`
	Pod       string `json:"pod"`
	PodUID    string `json:"pod_uid"`
	Node      string `json:"node"`
	NodeUID   string `json:"node_uid"`
	Phase     string `json:"phase"`
}
type ServiceIdentity struct {
	Namespace string `json:"namespace"`
	Name      string `json:"name"`
	UID       string `json:"uid"`
	Match     string `json:"match"`
}
type Snapshot struct {
	PodSpecs    map[string]Pod
	Services    []Service
	Pods        map[string]Identity
	Cgroups     map[uint64]string
	CgroupPaths map[uint64]string // sampled inventory, including cgroups outside the selected Pods
	VIPs        map[netip.AddrPort]ServiceIdentity
	Membership  map[string][]ServiceIdentity // Pod UID + target port; never a guessed selector match
	Updated     time.Time
}
type Metadata struct {
	mu                                              sync.RWMutex
	snapshot                                        Snapshot
	client                                          *http.Client
	baseURL, tokenFile, namespace, node, cgroupRoot string
	lastSeen                                        map[string]time.Time
}

func NewMetadata(namespace, node, cgroupRoot string) (*Metadata, error) {
	if node == "" {
		return nil, fmt.Errorf("nodeName/NODE_NAME is required in Kubernetes mode")
	}
	const sa = "/var/run/secrets/kubernetes.io/serviceaccount/"
	ca, err := os.ReadFile(sa + "ca.crt")
	if err != nil {
		return nil, err
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(ca) {
		return nil, fmt.Errorf("invalid Kubernetes CA")
	}
	host := os.Getenv("KUBERNETES_SERVICE_HOST")
	port := os.Getenv("KUBERNETES_SERVICE_PORT_HTTPS")
	if port == "" {
		port = "443"
	}
	if host == "" {
		return nil, fmt.Errorf("KUBERNETES_SERVICE_HOST is missing")
	}
	if strings.Contains(host, ":") {
		host = "[" + host + "]"
	}
	return &Metadata{client: &http.Client{Timeout: 10 * time.Second, Transport: &http.Transport{
		TLSClientConfig: &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12},
	}}, baseURL: "https://" + host + ":" + port, tokenFile: sa + "token",
		namespace: namespace, node: node, cgroupRoot: cgroupRoot, lastSeen: map[string]time.Time{}}, nil
}

func (m *Metadata) get(ctx context.Context, path string, out any) error {
	// Projected service-account tokens rotate; read the current token each time.
	token, err := os.ReadFile(m.tokenFile)
	if err != nil {
		return err
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, m.baseURL+path, nil)
	if err != nil {
		return err
	}
	request.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(token)))
	response, err := m.client.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("Kubernetes %s: HTTP %d", path, response.StatusCode)
	}
	return json.NewDecoder(response.Body).Decode(out)
}

func (m *Metadata) Refresh(ctx context.Context) error {
	ns := ""
	if m.namespace != "" {
		ns = "/namespaces/" + url.PathEscape(m.namespace)
	}
	var pods struct {
		Items []Pod `json:"items"`
	}
	var services struct {
		Items []Service `json:"items"`
	}
	var slices struct {
		Items []EndpointSlice `json:"items"`
	}
	var node struct {
		Metadata ObjectMeta `json:"metadata"`
	}
	if err := m.get(ctx, "/api/v1"+ns+"/pods?fieldSelector="+url.QueryEscape("spec.nodeName="+m.node), &pods); err != nil {
		return err
	}
	if err := m.get(ctx, "/api/v1"+ns+"/services", &services); err != nil {
		return err
	}
	if err := m.get(ctx, "/apis/discovery.k8s.io/v1"+ns+"/endpointslices", &slices); err != nil {
		return err
	}
	if err := m.get(ctx, "/api/v1/nodes/"+url.PathEscape(m.node), &node); err != nil {
		return err
	}
	now := time.Now()
	snapshot := makeSnapshot(pods.Items, services.Items, slices.Items, node.Metadata.UID, now)
	m.mu.RLock()
	previous := m.snapshot
	m.mu.RUnlock()
	for uid := range snapshot.Pods {
		m.lastSeen[uid] = now
	}
	// Retain recently deleted Pod identities for late perf events. UID prevents
	// attribution to a new Pod which reuses the same name or IP.
	for uid, pod := range previous.Pods {
		if _, present := snapshot.Pods[uid]; !present && now.Sub(m.lastSeen[uid]) < 5*time.Minute {
			pod.Phase = "Deleted"
			snapshot.Pods[uid] = pod
		}
	}
	for uid, seen := range m.lastSeen {
		if now.Sub(seen) >= 5*time.Minute {
			delete(m.lastSeen, uid)
		}
	}
	cgroups, paths, err := scanCgroupInventory(m.cgroupRoot, snapshot.Pods)
	if err != nil {
		return err
	}
	for id, uid := range previous.Cgroups {
		if _, ok := snapshot.Pods[uid]; ok {
			snapshot.Cgroups[id] = uid
		}
	}
	for id, uid := range cgroups {
		snapshot.Cgroups[id] = uid
	}
	snapshot.CgroupPaths = paths
	m.mu.Lock()
	m.snapshot = snapshot
	m.mu.Unlock()
	return nil
}

func makeSnapshot(pods []Pod, services []Service, slices []EndpointSlice, nodeUID string, now time.Time) Snapshot {
	s := Snapshot{Pods: map[string]Identity{}, Cgroups: map[uint64]string{}, VIPs: map[netip.AddrPort]ServiceIdentity{}, Membership: map[string][]ServiceIdentity{}, Updated: now}
	s.PodSpecs, s.Services = map[string]Pod{}, services
	for _, pod := range pods {
		s.PodSpecs[pod.Metadata.UID] = pod
		s.Pods[pod.Metadata.UID] = Identity{Namespace: pod.Metadata.Namespace, Pod: pod.Metadata.Name, PodUID: pod.Metadata.UID, Node: pod.Spec.NodeName, NodeUID: nodeUID, Phase: pod.Status.Phase}
	}
	byName := map[string]ServiceIdentity{}
	for _, service := range services {
		id := ServiceIdentity{Namespace: service.Metadata.Namespace, Name: service.Metadata.Name, UID: service.Metadata.UID, Match: "cluster_ip"}
		byName[id.Namespace+"/"+id.Name] = id
		ips := service.Spec.ClusterIPs
		if len(ips) == 0 {
			ips = []string{service.Spec.ClusterIP}
		}
		for _, ip := range ips {
			addr, err := netip.ParseAddr(ip)
			if err != nil {
				continue
			}
			for _, port := range service.Spec.Ports {
				if port.Protocol == "TCP" || port.Protocol == "" {
					s.VIPs[netip.AddrPortFrom(addr.Unmap(), port.Port)] = id
				}
			}
		}
	}
	for _, slice := range slices {
		service, ok := byName[slice.Metadata.Namespace+"/"+slice.Metadata.Labels["kubernetes.io/service-name"]]
		if !ok {
			continue
		}
		service.Match = "endpoint_membership"
		for _, endpoint := range slice.Endpoints {
			if endpoint.TargetRef == nil || endpoint.TargetRef.UID == "" {
				continue
			}
			for _, port := range slice.Ports {
				if port.Port == nil || (port.Protocol != nil && *port.Protocol != "TCP") {
					continue
				}
				key := membershipKey(endpoint.TargetRef.UID, *port.Port)
				found := false
				for _, existing := range s.Membership[key] {
					if existing.UID == service.UID {
						found = true
					}
				}
				if !found {
					s.Membership[key] = append(s.Membership[key], service)
				}
			}
		}
	}
	return s
}

var podUIDPattern = regexp.MustCompile(`pod([0-9a-f]{8}[-_][0-9a-f]{4}[-_][0-9a-f]{4}[-_][0-9a-f]{4}[-_][0-9a-f]{12})`)
var compactPodPathPattern = regexp.MustCompile(`pod[0-9a-f]{32}([/.]|$)`)

func scanCgroups(root string, pods map[string]Identity) (map[uint64]string, error) {
	mapped, _, err := scanCgroupInventory(root, pods)
	return mapped, err
}

func scanCgroupInventory(root string, pods map[string]Identity) (map[uint64]string, map[uint64]string, error) {
	if _, err := os.Stat(filepath.Join(root, "cgroup.controllers")); err != nil {
		return nil, nil, fmt.Errorf("cgroup v2 mount required at %s: %w", root, err)
	}
	result := map[uint64]string{}
	paths := map[uint64]string{}
	err := filepath.WalkDir(root, func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			if path == root {
				return err
			}
			return nil
		}
		if !entry.IsDir() {
			return nil
		}
		info, err := entry.Info()
		if err != nil {
			return nil
		}
		if stat, ok := info.Sys().(*syscall.Stat_t); ok {
			relative, err := filepath.Rel(root, path)
			if err != nil {
				return err
			}
			paths[stat.Ino] = relative
			match := podUIDPattern.FindStringSubmatch(path)
			if len(match) != 0 {
				uid := strings.ReplaceAll(match[1], "_", "-")
				if _, ok := pods[uid]; ok {
					result[stat.Ino] = uid
				}
			}
		}
		return nil
	})
	return result, paths, err
}

// Diagnostic scope only: it never changes attribution, queueing or health.
func (m *Metadata) cgroupDetail(id uint64) (path, scope string) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	path, found := m.snapshot.CgroupPaths[id]
	if _, ok := m.snapshot.Cgroups[id]; ok {
		return path, "mapped_pod"
	}
	if !found {
		return "", "missing_cgroup"
	}
	if podUIDPattern.MatchString(path) || compactPodPathPattern.MatchString(path) {
		return path, "unmapped_pod"
	}
	return path, "non_pod_cgroup"
}

func membershipKey(uid string, port uint16) string { return fmt.Sprintf("%s:%d", uid, port) }

func (m *Metadata) Resolve(cgroup uint64, kind uint8, localPort uint16, remote netip.AddrPort) (Identity, ServiceIdentity, bool) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	uid := m.snapshot.Cgroups[cgroup]
	pod, ok := m.snapshot.Pods[uid]
	if !ok {
		return Identity{}, ServiceIdentity{}, false
	}
	if kind != Accept {
		service, found := m.snapshot.VIPs[remote]
		if found {
			return pod, service, true
		}
		return pod, ServiceIdentity{Match: "unresolved"}, true
	}
	services := m.snapshot.Membership[membershipKey(uid, localPort)]
	if len(services) == 1 {
		return pod, services[0], true
	}
	match := "unresolved"
	if len(services) > 1 {
		match = "ambiguous"
	}
	return pod, ServiceIdentity{Match: match}, true
}

func (m *Metadata) Pods() ([]Identity, time.Time, int) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	pods := make([]Identity, 0, len(m.snapshot.Pods))
	for _, pod := range m.snapshot.Pods {
		pods = append(pods, pod)
	}
	sort.Slice(pods, func(i, j int) bool { return pods[i].Pod < pods[j].Pod })
	return pods, m.snapshot.Updated, len(m.snapshot.Cgroups)
}
