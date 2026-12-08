package center

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

func TestRetiredPXEArchiveSurvivesLegacyStateWrite(t *testing.T) {
	s, e := pxeFixture(t, "rocky-9")
	url := "/api/pxe/entries/" + e.ID
	mustCode(t, request(s, "POST", url+"/enabled", s.admin, map[string]bool{"enabled": false}), 200)
	mustCode(t, request(s, "DELETE", url, s.admin, map[string]bool{"bindings_removed": true}), 200)
	current := s.store.snapshot()
	entry := current.RetiredPXEEntries[0]
	archive, err := json.Marshal(map[string]any{"schema": 1, "entries": []RetiredPXEEntry{entry, entry}})
	if err != nil {
		t.Fatal(err)
	}
	dir := filepath.Dir(s.store.path)
	archivePath := filepath.Join(dir, retiredPXEArchiveName)
	if err = os.WriteFile(archivePath, archive, 0600); err != nil {
		t.Fatal(err)
	}
	// Alpha.72 does not represent retired_pxe_entries. A legacy write both
	// removes that field and may add legitimate changes to machines or jobs.
	legacy := struct {
		Schema     int               `json:"schema"`
		Machines   []Machine         `json:"machines"`
		Jobs       []PrivateJob      `json:"jobs"`
		PXEEntries []PrivatePXEEntry `json:"pxe_entries,omitempty"`
		PXETickets []PXETicket       `json:"pxe_tickets,omitempty"`
	}{Schema: 1, Machines: []Machine{{ID: "legacy-node"}}, Jobs: current.Jobs}
	raw, err := json.Marshal(legacy)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(s.store.path, raw, 0600); err != nil {
		t.Fatal(err)
	}
	recovered, err := openStore(dir)
	if err != nil {
		t.Fatal(err)
	}
	st := recovered.snapshot()
	if len(st.PXEEntries) != 0 || !reflect.DeepEqual(st.RetiredPXEEntries, current.RetiredPXEEntries) || !reflect.DeepEqual(st.Machines, legacy.Machines) {
		t.Fatal("legacy changes or retired entry were lost")
	}
	saved, err := os.ReadFile(s.store.path)
	if err != nil {
		t.Fatal(err)
	}
	var disk State
	if err = json.Unmarshal(saved, &disk); err != nil || !reflect.DeepEqual(st.RetiredPXEEntries, disk.RetiredPXEEntries) {
		t.Fatal("restored history was not persisted")
	}
	before, err := os.Stat(s.store.path)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = openStore(dir); err != nil {
		t.Fatal(err)
	}
	after, err := os.Stat(s.store.path)
	if err != nil || !os.SameFile(before, after) {
		t.Fatal("an unchanged archive caused another state replacement")
	}
	remaining, err := os.ReadFile(archivePath)
	if err != nil || !bytes.Equal(archive, remaining) {
		t.Fatal("the compatibility archive is no longer available for another downgrade")
	}
}

func TestRetiredPXEArchiveRejectsInconsistentHistory(t *testing.T) {
	entry := RetiredPXEEntry{PXEEntry: PXEEntry{ID: strings.Repeat("a", 24), ISO: "disk.iso", Preparation: &Preparation{}}, RetiredAt: time.Now().UTC()}
	original := State{Schema: 1, Machines: []Machine{}, Jobs: []PrivateJob{}, RetiredPXEEntries: []RetiredPXEEntry{entry}}
	changed := entry
	changed.ISO = "different.iso"
	envelope := func(e any) map[string]any { return map[string]any{"schema": 1, "entries": []any{e}} }
	for _, tc := range []struct {
		name   string
		body   any
		active bool
	}{
		{"conflicting receipt", envelope(changed), false},
		{"active ID", envelope(entry), true},
		{"future version", map[string]any{"schema": 2, "entries": []any{}}, false},
		{"null entries", map[string]any{"schema": 1, "entries": nil}, false},
		{"private field", envelope(map[string]any{"id": entry.ID, "retired_at": entry.RetiredAt, "preparation": map[string]any{}, "token": "private-fixture"}), false},
		{"private preparation field", envelope(map[string]any{"id": entry.ID, "retired_at": entry.RetiredAt, "preparation": map[string]any{"password_hash": "private-fixture"}}), false},
		{"missing preparation", envelope(map[string]any{"id": entry.ID, "retired_at": entry.RetiredAt}), false},
		{"missing retirement time", envelope(map[string]any{"id": entry.ID, "preparation": map[string]any{}}), false},
		{"invalid identity", envelope(map[string]any{"id": "not-an-ID", "retired_at": entry.RetiredAt, "preparation": map[string]any{}}), false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			st := original
			if tc.active {
				st.PXEEntries = []PrivatePXEEntry{{PXEEntry: entry.PXEEntry}}
			}
			statePath := filepath.Join(dir, "state.json")
			before, err := json.Marshal(st)
			if err != nil {
				t.Fatal(err)
			}
			if err = os.WriteFile(statePath, before, 0600); err != nil {
				t.Fatal(err)
			}
			archive, err := json.Marshal(tc.body)
			if err != nil {
				t.Fatal(err)
			}
			archivePath := filepath.Join(dir, retiredPXEArchiveName)
			if err = os.WriteFile(archivePath, archive, 0600); err != nil {
				t.Fatal(err)
			}
			if _, err = openStore(dir); err == nil {
				t.Fatal("accepted inconsistent archived history")
			}
			for path, want := range map[string][]byte{statePath: before, archivePath: archive} {
				got, err := os.ReadFile(path)
				if err != nil || !bytes.Equal(got, want) {
					t.Fatal("failed recovery changed stored evidence")
				}
			}
		})
	}
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, retiredPXEArchiveName), []byte(`{"schema":1,"entries":[]}`), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := openStore(dir); err == nil {
		t.Fatal("initialized an empty database using only the rollback archive")
	}
}
