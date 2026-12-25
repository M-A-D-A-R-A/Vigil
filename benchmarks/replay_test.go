package main

import (
	"bytes"
	l "go.opentelemetry.io/proto/otlp/logs/v1"
	s "go.opentelemetry.io/proto/otlp/trace/v1"
	"google.golang.org/protobuf/proto"
	"testing"
)

func TestReplay(t *testing.T) {
	limit, batch = 6, 100
	root := Record{Trace: "abcdef01234567890000000000000001", Span: "0000000000000002", Name: "start", Service: "frontend"}
	child := root
	child.Service = "agent"
	child.Parent = root.Span
	child.Span = "0000000000000003"
	log := child
	log.Log = true
	rows := []Record{root, child, log}
	a, b, c := makeJob(rows, 0, 111), makeJob(rows, 2, 111), makeJob(rows, 3, 111)
	if a.Count != 2 || b.Count != 1 || c.Count != 2 || b.Path != "/v1/logs" {
		t.Fatal("mixed signal boundaries")
	}
	var one, two s.TracesData
	var logs l.LogsData
	must(proto.Unmarshal(a.Data, &one))
	must(proto.Unmarshal(c.Data, &two))
	must(proto.Unmarshal(b.Data, &logs))
	x := one.ResourceSpans[0].ScopeSpans[0].Spans[0]
	y := one.ResourceSpans[1].ScopeSpans[0].Spans[0]
	z := logs.ResourceLogs[0].ScopeLogs[0].LogRecords[0]
	if !bytes.Equal(x.TraceId, y.TraceId) || !bytes.Equal(y.ParentSpanId, x.SpanId) || !bytes.Equal(y.SpanId, z.SpanId) || bytes.Equal(x.TraceId, two.ResourceSpans[0].ScopeSpans[0].Spans[0].TraceId) {
		t.Fatal("lost or reused trace identity")
	}
}
