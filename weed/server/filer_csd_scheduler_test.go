package weed_server

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestRankComputeReplicasPrefersCSD(t *testing.T) {
	csdServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != csdStatusPath {
			http.NotFound(w, r)
			return
		}
		w.Write([]byte(`{"csd_enabled":true,"csd_endpoint":"http://127.0.0.1:18090"}`))
	}))
	defer csdServer.Close()

	cpuServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != csdStatusPath {
			http.NotFound(w, r)
			return
		}
		w.Write([]byte(`{"csd_enabled":false}`))
	}))
	defer cpuServer.Close()

	fs := &FilerServer{csdCache: make(map[string]csdReplicaCapability)}
	urls := []string{csdServer.URL, cpuServer.URL}
	for i := 0; i < 100; i++ {
		ranked := fs.rankComputeReplicas(context.Background(), urls)
		if len(ranked) != 2 {
			t.Fatalf("iteration %d: got %d ranked replicas, want 2", i, len(ranked))
		}
		if ranked[0] != csdServer.URL {
			t.Fatalf("iteration %d: CSD-aware scheduler picked %q instead of CSD replica %q",
				i, ranked[0], csdServer.URL)
		}
	}
}

func TestRankComputeReplicasStableWhenAllCSD(t *testing.T) {
	var servers []*httptest.Server
	var urls []string
	for i := 0; i < 3; i++ {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Write([]byte(`{"csd_enabled":true}`))
		}))
		defer srv.Close()
		servers = append(servers, srv)
		urls = append(urls, srv.URL)
	}
	fs := &FilerServer{csdCache: make(map[string]csdReplicaCapability)}
	first := fs.rankComputeReplicas(context.Background(), urls)[0]
	for i := 0; i < 50; i++ {
		if got := fs.rankComputeReplicas(context.Background(), urls)[0]; got != first {
			t.Fatalf("iteration %d: ranking changed across runs: %q vs %q", i, got, first)
		}
	}
}

func TestRankComputeReplicasPrefersLessLoaded(t *testing.T) {
	busy := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"csd_enabled":true}`))
	}))
	defer busy.Close()
	idle := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"csd_enabled":true}`))
	}))
	defer idle.Close()

	fs := &FilerServer{
		csdCache:         make(map[string]csdReplicaCapability),
		csdInflightBytes: map[string]int64{csdHostOf(busy.URL): 5},
		csdInflightReqs:  make(map[string]int64),
	}
	ranked := fs.rankComputeReplicas(context.Background(), []string{busy.URL, idle.URL})
	if ranked[0] != idle.URL {
		t.Fatalf("load-aware scheduler picked busy %q, want idle %q", ranked[0], idle.URL)
	}
}

func TestRankAndReserveIncrementsInflight(t *testing.T) {
	one := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"csd_enabled":true}`))
	}))
	defer one.Close()
	two := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"csd_enabled":true}`))
	}))
	defer two.Close()

	fs := &FilerServer{
		csdCache:         make(map[string]csdReplicaCapability),
		csdInflightBytes: make(map[string]int64),
		csdInflightReqs:  make(map[string]int64),
	}
	first, releaseFirst, err := fs.rankAndReserve(context.Background(), []string{one.URL, two.URL}, 4096, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	second, _, err := fs.rankAndReserve(context.Background(), []string{one.URL, two.URL}, 4096, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	if first == second {
		t.Fatalf("rankAndReserve selected the same replica twice: %s", first)
	}
	releaseFirst()
	third, _, err := fs.rankAndReserve(context.Background(), []string{one.URL, two.URL}, 4096, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	if third != first {
		t.Fatalf("after release, expected original first replica %s, got %s", first, third)
	}
}

func TestParseComputeSchedulePolicy(t *testing.T) {
	tests := []struct {
		raw     string
		want    computeSchedulePolicy
		wantErr bool
	}{
		{raw: "", want: schedulePolicyCSDLoadFailover},
		{raw: "random", want: schedulePolicyRandom},
		{raw: "load", want: schedulePolicyLoad},
		{raw: "csd", want: schedulePolicyCSD},
		{raw: "csd-load", want: schedulePolicyCSDLoad},
		{raw: "csd-load-failover", want: schedulePolicyCSDLoadFailover},
		{raw: "unknown", wantErr: true},
	}
	for _, test := range tests {
		got, err := parseComputeSchedulePolicy(test.raw)
		if (err != nil) != test.wantErr {
			t.Fatalf("parseComputeSchedulePolicy(%q) error = %v, wantErr %t", test.raw, err, test.wantErr)
		}
		if !test.wantErr && got != test.want {
			t.Fatalf("parseComputeSchedulePolicy(%q) = %q, want %q", test.raw, got, test.want)
		}
	}
}

func TestComputeFetchAttemptLimit(t *testing.T) {
	for _, policy := range []computeSchedulePolicy{
		schedulePolicyRandom, schedulePolicyLoad, schedulePolicyCSD, schedulePolicyCSDLoad,
	} {
		if got := computeFetchAttemptLimit(policy, 3); got != 1 {
			t.Fatalf("policy %s attempt limit = %d, want 1", policy, got)
		}
	}
	if got := computeFetchAttemptLimit(schedulePolicyCSDLoadFailover, 3); got != 3 {
		t.Fatalf("failover attempt limit = %d, want 3", got)
	}
}

func TestRankCandidatesForPolicyLoadIgnoresCapability(t *testing.T) {
	busyCSD := csdCandidate{Host: "csd:8080", CSDEnabled: true, ProbeLatencyMs: 1}
	idleStorage := csdCandidate{Host: "storage:8080", CSDEnabled: false, ProbeLatencyMs: 2}
	loadOf := func(host string) csdLoad {
		if host == busyCSD.Host {
			return csdLoad{Bytes: 8 << 20, Reqs: 1}
		}
		return csdLoad{}
	}
	ranked := rankCandidatesForPolicy(
		[]csdCandidate{busyCSD, idleStorage}, loadOf, nil, nil, 8<<20, schedulePolicyLoad,
	)
	if ranked[0].Host != idleStorage.Host {
		t.Fatalf("load policy should prefer idle non-CSD replica %q, got %q",
			idleStorage.Host, ranked[0].Host)
	}
}

func TestRankCandidatesForPolicyRandomExploresAllReplicas(t *testing.T) {
	candidates := []csdCandidate{
		{Host: "csd-a:8080", CSDEnabled: true},
		{Host: "storage:8080", CSDEnabled: false},
	}
	seen := make(map[string]int)
	for i := 0; i < 200; i++ {
		ranked := rankCandidatesForPolicy(candidates, nil, nil, nil, 0, schedulePolicyRandom)
		if len(ranked) != 2 {
			t.Fatalf("iteration %d: got %d candidates, want 2", i, len(ranked))
		}
		seen[ranked[0].Host]++
	}
	if seen["csd-a:8080"] == 0 || seen["storage:8080"] == 0 {
		t.Fatalf("random policy did not explore both replicas: %v", seen)
	}
}

func TestRankCandidatesForPolicyCSDIgnoresLoad(t *testing.T) {
	busy := csdCandidate{Host: "a:8080", CSDEnabled: true, ProbeLatencyMs: 1}
	idle := csdCandidate{Host: "b:8080", CSDEnabled: true, ProbeLatencyMs: 2}
	loadOf := func(host string) csdLoad {
		if host == busy.Host {
			return csdLoad{Bytes: 8 << 20, Reqs: 1}
		}
		return csdLoad{}
	}
	csdRanked := rankCandidatesForPolicy([]csdCandidate{busy, idle}, loadOf, nil, nil, 8<<20, schedulePolicyCSD)
	if csdRanked[0].Host != busy.Host {
		t.Fatalf("csd policy should ignore load and keep deterministic preference %q, got %q", busy.Host, csdRanked[0].Host)
	}
	loadRanked := rankCandidatesForPolicy([]csdCandidate{busy, idle}, loadOf, nil, nil, 8<<20, schedulePolicyCSDLoad)
	if loadRanked[0].Host != idle.Host {
		t.Fatalf("csd-load policy should prefer idle replica %q, got %q", idle.Host, loadRanked[0].Host)
	}
}
