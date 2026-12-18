package s3api

import (
	"net/url"
	"testing"
)

func TestComputeForwardQueryPreservesOperatorParameters(t *testing.T) {
	input := url.Values{
		"x-compute":       {"ignored-operation"},
		"k":               {"5"},
		"rec":             {"4096"},
		"q":               {"AAEC/w=="},
		"on_stale":        {"fail"},
		"X-Amz-Signature": {"signature"},
	}

	got := computeForwardQuery(input, "real_image_topk")
	if got.Get("compute") != "real_image_topk" {
		t.Fatalf("compute = %q", got.Get("compute"))
	}
	for key, want := range map[string]string{
		"k": "5", "rec": "4096", "q": "AAEC/w==", "on_stale": "fail",
	} {
		if got.Get(key) != want {
			t.Fatalf("%s = %q, want %q", key, got.Get(key), want)
		}
	}
	if got.Get("x-compute") != "" {
		t.Fatalf("x-compute leaked into filer query: %q", got.Get("x-compute"))
	}
	if got.Get("X-Amz-Signature") != "" {
		t.Fatalf("S3 signing parameter leaked into filer query: %q", got.Get("X-Amz-Signature"))
	}
}
