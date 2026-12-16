// Package loadtest supplies a shared closed-loop driver for the Go test binaries.
package loadtest

import (
	"fmt"
	"os"
	"slices"
	"strconv"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func Run(t *testing.T, prepare func(int) func()) {
	if os.Getenv("STREAMREDACT_LOAD") == "" {
		t.Skip("run a load driver from benchmarks/")
	}
	n, err := strconv.Atoi(os.Getenv("STREAMREDACT_LOAD"))
	if err != nil || n < 1 || n > 32 {
		t.Fatal("bad worker count")
	}
	duration, err := time.ParseDuration(os.Getenv("STREAMREDACT_DURATION"))
	if err != nil || duration <= 0 {
		t.Fatal("bad duration")
	}
	scan := prepare(n)
	scan()
	var stop atomic.Bool
	var wg sync.WaitGroup
	ready := make(chan struct{})
	samples := make([][]int64, n)
	counts := make([]int, n)
	for i := 0; i < n; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ring := make([]int64, 16384)
			<-ready
			count := 0
			for !stop.Load() {
				start := time.Now()
				scan()
				ring[count%len(ring)] = time.Since(start).Nanoseconds()
				count++
			}
			samples[i] = ring[:min(len(ring), count)]
			counts[i] = count
		}()
	}
	fmt.Println("ready")
	time.Sleep(100 * time.Millisecond)
	start := time.Now()
	close(ready)
	time.Sleep(duration)
	stop.Store(true)
	wg.Wait()
	wall := time.Since(start).Seconds()
	var values []int64
	total := 0
	for i, v := range samples {
		values = append(values, v...)
		total += counts[i]
	}
	slices.Sort(values)
	if len(values) == 0 {
		t.Fatal("no samples")
	}
	fmt.Printf("%d,%f,%d,%d,%d,%d\n", total, wall, len(values), percentile(values, 50), percentile(values, 95), percentile(values, 99))
	time.Sleep(100 * time.Millisecond)
}

func percentile(values []int64, p int) int64 { return values[(len(values)*p+99)/100-1] }
