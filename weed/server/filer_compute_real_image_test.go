package weed_server

import "testing"

func TestRealImageTopKUsesTopKAggregation(t *testing.T) {
	if !isTopKOperation(realImageSearchOperation) {
		t.Fatal("real_image_topk must use partial-top-k merging")
	}
	if !isTopKOperation(imageSearchOperation) {
		t.Fatal("img_topk must remain a top-k operation")
	}
	if isTopKOperation("file_sum64") {
		t.Fatal("additive operators must not use top-k merging")
	}
}

func TestMergeRealImageTopKResults(t *testing.T) {
	got, err := mergeTopKResults([][]byte{
		[]byte("10:20,11:30"),
		[]byte("20:10,21:40"),
	}, 3)
	if err != nil {
		t.Fatal(err)
	}
	const want = "20:10,10:20,11:30"
	if got != want {
		t.Fatalf("mergeTopKResults() = %q, want %q", got, want)
	}
}
