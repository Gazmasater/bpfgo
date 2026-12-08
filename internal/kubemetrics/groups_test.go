package kubemetrics

import (
	"encoding/json"
	"testing"
	"time"
)

func TestReplicaSignatureAndInventory(t *testing.T) {
	var pod Pod
	if err := json.Unmarshal([]byte(`{"metadata":{"uid":"pod-uid","name":"api-1","namespace":"lab","labels":{"app":"api","pod-template-hash":"version1"},"ownerReferences":[{"uid":"replicaset-uid","kind":"ReplicaSet","controller":true}]},"spec":{"nodeName":"node","containers":[{"name":"api","image":"api:v1","env":[{"name":"POD_NAME","valueFrom":{"fieldRef":{"fieldPath":"metadata.name"}}}],"volumeMounts":[{"name":"kube-api-access-abc","mountPath":"/token"}]}]},"status":{"phase":"Running","containerStatuses":[{"name":"api","imageID":"sha256:abc"}]}}`), &pod); err != nil {
		t.Fatal(err)
	}
	signature := replicaSignature(pod)
	if signature == "" {
		t.Fatal("signature missing")
	}
	copy := pod
	copy.Metadata.Name = "api-2"
	copy.Metadata.UID = "pod-uid-2"
	copy.Spec.Containers = []json.RawMessage{json.RawMessage(`{"name":"api","image":"api:v1","env":[{"name":"POD_NAME","valueFrom":{"fieldRef":{"fieldPath":"metadata.name"}}}],"volumeMounts":[{"name":"kube-api-access-xyz","mountPath":"/token"}]}`)}
	if replicaSignature(copy) != signature {
		t.Fatal("per-Pod token mount changed replica identity")
	}
	copy.Spec.Containers = []json.RawMessage{json.RawMessage(`{"name":"api","image":"api:v2"}`)}
	if replicaSignature(copy) == signature {
		t.Fatal("different container definition treated as equivalent")
	}
	m := &Metadata{snapshot: makeSnapshot([]Pod{pod}, nil, nil, "node-uid", time.Now())}
	m.snapshot.Cgroups[100] = pod.Metadata.UID
	i := m.GroupInventory()
	if len(i.Members) != 1 || !i.Members[0].Mapped || i.Members[0].Signature != signature {
		t.Fatal(i)
	}
	pod.Status.Phase = "Succeeded"
	m.snapshot = makeSnapshot([]Pod{pod}, nil, nil, "node-uid", time.Now())
	if len(m.GroupInventory().Members) != 0 {
		t.Fatal("completed Pod included in group")
	}
}
