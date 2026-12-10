package loadtest

import "testing"

func TestNearestRank(t *testing.T) {
	values := []int64{1, 2, 3, 4, 5}
	if percentile(values, 50) != 3 || percentile(values, 95) != 5 || percentile(values, 99) != 5 {
		t.Fatal("unexpected latency percentile")
	}
}
