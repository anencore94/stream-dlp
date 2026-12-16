package loadtest

import "testing"

func TestNearestRank(t *testing.T) {
	values := []int64{1, 2, 3, 4, 5}
	if percentile(values, 50) != 3 || percentile(values, 95) != 5 || percentile(values, 99) != 5 {
		t.Fatal("unexpected latency percentile")
	}
}

func TestStreamRedactLoadSettings(t *testing.T) {
	t.Setenv("STREAMREDACT_LOAD", "1")
	t.Setenv("STREAMREDACT_DURATION", "25ms")
	calls := 0
	Run(t, func(workers int) func() {
		if workers != 1 {
			t.Fatalf("expected one worker, got %d", workers)
		}
		return func() { calls++ }
	})
	if calls < 2 {
		t.Fatal("expected a warmup and at least one measured call")
	}
}
