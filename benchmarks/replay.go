// Replay the same ordered, sanitized OTLP records through either HTTP receiver.
package main

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	c "go.opentelemetry.io/proto/otlp/common/v1"
	l "go.opentelemetry.io/proto/otlp/logs/v1"
	r "go.opentelemetry.io/proto/otlp/resource/v1"
	t "go.opentelemetry.io/proto/otlp/trace/v1"
	"google.golang.org/protobuf/proto"
	"io"
	"net/http"
	"os"
	"sort"
	"strconv"
	"sync"
	"time"
)

type Record struct {
	Service, Trace, Span, Parent, Name, Evidence string
	Ts, Duration                                 uint64
	Log, Error, Product                          bool
}
type Job struct {
	Path         string
	Data         []byte
	First, Count int
}

func attr(k, v string) *c.KeyValue {
	return &c.KeyValue{Key: k, Value: &c.AnyValue{Value: &c.AnyValue_StringValue{StringValue: v}}}
}
func unhex(x string) []byte { b, e := hex.DecodeString(x); must(e); return b }
func must(e error) {
	if e != nil {
		panic(e)
	}
}
func num(s string) int { v, e := strconv.Atoi(s); must(e); return v }
func makeJob(rows []Record, start int, epoch uint64) Job {
	var spans t.TracesData
	var logs l.LogsData
	log := rows[start%len(rows)].Log
	var prev string
	i := start
	for ; i < limit && i < start+batch; i++ {
		x := rows[i%len(rows)]
		if x.Log != log {
			break
		}
		id := unhex(x.Trace)
		binary.BigEndian.PutUint64(id, uint64(i/len(rows)+1))
		ts := epoch + uint64(i)*1000
		at := []*c.KeyValue{attr("bench_id", strconv.Itoa(i)), attr("bench_service", x.Service), attr("bench_product", strconv.FormatBool(x.Product)), attr("bench_error", strconv.FormatBool(x.Error)), attr("bench_name", x.Name)}
		if x.Evidence != "" {
			at = append(at, attr("bench_digest", x.Evidence))
		}
		if i == start || x.Service != prev {
			res := &r.Resource{Attributes: []*c.KeyValue{attr("service.name", x.Service)}}
			if log {
				logs.ResourceLogs = append(logs.ResourceLogs, &l.ResourceLogs{Resource: res, ScopeLogs: []*l.ScopeLogs{{}}})
			} else {
				spans.ResourceSpans = append(spans.ResourceSpans, &t.ResourceSpans{Resource: res, ScopeSpans: []*t.ScopeSpans{{}}})
			}
			prev = x.Service
		}
		if log {
			sc := logs.ResourceLogs[len(logs.ResourceLogs)-1].ScopeLogs[0]
			sev := l.SeverityNumber_SEVERITY_NUMBER_INFO
			if x.Error {
				sev = l.SeverityNumber_SEVERITY_NUMBER_ERROR
			}
			sc.LogRecords = append(sc.LogRecords, &l.LogRecord{TraceId: id, SpanId: unhex(x.Span), EventName: x.Name, TimeUnixNano: ts, SeverityNumber: sev, Attributes: at, Body: attr("", x.Name).Value})
		} else {
			sc := spans.ResourceSpans[len(spans.ResourceSpans)-1].ScopeSpans[0]
			st := t.Status_STATUS_CODE_OK
			if x.Error {
				st = t.Status_STATUS_CODE_ERROR
			}
			sc.Spans = append(sc.Spans, &t.Span{TraceId: id, SpanId: unhex(x.Span), ParentSpanId: unhex(x.Parent), Name: x.Name, StartTimeUnixNano: ts, EndTimeUnixNano: ts + x.Duration, Attributes: at, Status: &t.Status{Code: st}})
		}
	}
	var data proto.Message = &spans
	path := "/v1/traces"
	if log {
		data = &logs
		path = "/v1/logs"
	}
	b, e := proto.Marshal(data)
	must(e)
	return Job{path, b, start, i - start}
}

var limit, batch int

func main() {
	// records path, loopback port, event limit, client count, batch ceiling, epoch, rate cap
	raw, e := os.ReadFile(os.Args[1])
	must(e)
	var rows []Record
	must(json.Unmarshal(raw, &rows))
	url := "http://127.0.0.1:" + strconv.Itoa(num(os.Args[2]))
	limit = num(os.Args[3])
	clients := num(os.Args[4])
	batch = num(os.Args[5])
	epoch, e := strconv.ParseUint(os.Args[6], 10, 64)
	must(e)
	rate := num(os.Args[7])
	if len(rows) == 0 || clients < 1 || limit < 1 || batch < 1 {
		panic("invalid workload")
	}
	key := os.Getenv("LAB_KEY")
	client := &http.Client{Timeout: 60 * time.Second, Transport: &http.Transport{MaxConnsPerHost: clients, MaxIdleConnsPerHost: clients}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	jobs := make(chan Job, clients*2)
	type sample struct {
		latency      float64
		count, bytes int
		err          error
	}
	result := make(chan sample, clients*2)
	start := time.Now()
	var wg sync.WaitGroup
	for w := 0; w < clients; w++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for j := range jobs {
				req, err := http.NewRequest("POST", url+j.Path, bytes.NewReader(j.Data))
				must(err)
				req.Header.Set("Content-Type", "application/x-protobuf")
				if key != "" {
					req.Header.Set("Authorization", "Bearer "+key)
				}
				then := time.Now()
				resp, err := client.Do(req)
				if err == nil {
					_, err = io.Copy(io.Discard, resp.Body)
					resp.Body.Close()
					if resp.StatusCode/100 != 2 {
						err = fmt.Errorf("HTTP %d", resp.StatusCode)
					}
				}
				result <- sample{time.Since(then).Seconds() * 1000, j.Count, len(j.Data), err}
			}
		}()
	}
	go func() {
		for i := 0; i < limit; {
			job := makeJob(rows, i, epoch)
			if rate > 0 {
				time.Sleep(time.Until(start.Add(time.Duration(float64(i) * 1e9 / float64(rate)))))
			}
			jobs <- job
			i += job.Count
		}
		close(jobs)
		wg.Wait()
		close(result)
	}()
	var latency []float64
	events, size, failed := 0, 0, 0
	for s := range result {
		if s.err != nil {
			if failed == 0 {
				fmt.Fprintln(os.Stderr, s.err)
			}
			failed += s.count
			continue
		}
		events += s.count
		size += s.bytes
		latency = append(latency, s.latency)
	}
	elapsed := time.Since(start).Seconds()
	if failed > 0 {
		panic(fmt.Sprintf("%d rejected or timed out", failed))
	}
	sort.Float64s(latency)
	out := map[string]any{"accepted": events, "seconds": elapsed, "payload_bytes": size, "requests": len(latency), "eps": float64(events) / elapsed}
	for _, p := range []int{50, 95, 99} {
		out[fmt.Sprintf("write_p%d", p)] = latency[(p*len(latency)-1)/100]
	}
	must(json.NewEncoder(os.Stdout).Encode(out))
}
