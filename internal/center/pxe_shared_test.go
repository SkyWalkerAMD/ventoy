package center

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestPXEEntryCorrectionAndRetirement(t *testing.T) {
	s, old := pxeFixture(t, "rocky-9", pxeConsole)
	entries := "/api/pxe/entries"
	url := entries + "/" + old.ID
	form := map[string]any{"label": "Corrected release", "profile": "rocky-10", "iso": old.ISO, "username": "newadmin", "ssh_key": "ssh-ed25519 public-fixture"}
	unbound := map[string]bool{"bindings_removed": true}
	mustCode(t, request(s, "PATCH", url, "", form), 401)
	mustCode(t, request(s, "DELETE", url, "", unbound), 401)
	mustCode(t, request(s, "PATCH", url, s.admin, form), 409)
	mustCode(t, request(s, "DELETE", url, s.admin, unbound), 409)
	mustCode(t, request(s, "POST", url+"/enabled", s.admin, map[string]bool{"enabled": false}), 200)
	mustCode(t, request(s, "PATCH", url, s.admin, form), 409)
	mustCode(t, request(s, "DELETE", url, s.admin, nil), 409)
	form["bindings_removed"] = true

	if err := s.store.update(func(st *State) error {
		st.Jobs = append(st.Jobs, PrivateJob{Job: Job{ID: "node-job", PXEEntryID: old.ID, State: "installing"}})
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	mustCode(t, request(s, "PATCH", url, s.admin, form), 409)
	mustCode(t, request(s, "DELETE", url, s.admin, unbound), 409)
	if err := s.store.update(func(st *State) error {
		addEvent(findJob(st, "node-job"), "installed", "")
		st.PXETickets = append(st.PXETickets, PXETicket{EntryID: old.ID, Expires: time.Now().Add(time.Minute)})
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	mustCode(t, request(s, "DELETE", url, s.admin, unbound), 409)
	mustCode(t, request(s, "POST", url+"/enabled", s.admin, map[string]bool{"enabled": false}), 200)

	w := request(s, "PATCH", url, s.admin, form)
	mustCode(t, w, 200)
	var replacement pxeEntryView
	if err := json.Unmarshal(w.Body.Bytes(), &replacement); err != nil {
		t.Fatal(err)
	}
	st := s.store.snapshot()
	e := findPXEEntry(&st, replacement.ID)
	if len(st.PXEEntries) != 1 || e == nil || e.ID == old.ID || e.Token == old.Token || e.Preparation != nil || e.Enabled || e.DiskPolicy != pxeConsole {
		t.Fatal("corrected entry did not become a new disabled draft with its existing disk policy")
	}
	if e.Request.PasswordHash != old.Request.PasswordHash || replacement.Username != "newadmin" || replacement.SSHKey != form["ssh_key"] {
		t.Fatal("correction lost the stored password or account changes")
	}
	if len(st.RetiredPXEEntries) != 1 || st.RetiredPXEEntries[0].Preparation.ScriptPath != old.Preparation.ScriptPath || findJob(&st, "node-job").PXEEntryID != old.ID || len(st.PXETickets) != 0 {
		t.Fatal("retirement lost evidence or retained a ticket")
	}
	overview := request(s, "GET", "/api/overview", s.admin, nil).Body.String()
	for _, secret := range []string{old.Request.PasswordHash, old.Token, e.Token} {
		if strings.Contains(overview, secret) || strings.Contains(w.Body.String(), secret) {
			t.Fatal("private entry credentials exposed")
		}
	}
	mustCode(t, request(s, "POST", "/pxe/"+old.ID+"/discover", old.Token, pxeInventory()), 409)
	mustCode(t, request(s, "DELETE", url, s.admin, unbound), 404)

	url = entries + "/" + e.ID
	form["label"], form["password_hash"], form["ssh_key"] = "Corrected draft", "$6$updated$"+strings.Repeat("b", 86), ""
	delete(form, "bindings_removed")
	mustCode(t, request(s, "PATCH", url, s.admin, form), 200)
	st = s.store.snapshot()
	draft := findPXEEntry(&st, e.ID)
	if draft == nil || draft.Token != e.Token || draft.Request.SSHKey != "" || draft.Request.PasswordHash != form["password_hash"] || len(st.RetiredPXEEntries) != 1 {
		t.Fatal("editing a draft changed its identity or failed to update its credentials")
	}
	mustCode(t, request(s, "POST", url+"/prepare", s.admin, nil), 200)
	mustCode(t, request(s, "POST", url+"/enabled", s.admin, map[string]bool{"enabled": true}), 200)
	mustCode(t, request(s, "POST", url+"/enabled", s.admin, map[string]bool{"enabled": false}), 200)
	source := filepath.Join(s.config.ISODir, old.ISO)
	if err := os.Rename(source, source+".withdrawn"); err != nil {
		t.Fatal(err)
	}
	mustCode(t, request(s, "DELETE", url, s.admin, unbound), 200)
	st = s.store.snapshot()
	if len(st.PXEEntries) != 0 || len(st.RetiredPXEEntries) != 2 || findJob(&st, "node-job") == nil {
		t.Fatal("retired entry remains in the release inventory or prior history was lost")
	}
	for _, archived := range st.RetiredPXEEntries {
		if _, err := os.Stat(filepath.Join(s.config.IVentoyRoot, archived.Preparation.ScriptPath)); err != nil {
			t.Fatal("retirement removed a native binding target", err)
		}
	}
	if err := os.Rename(source+".withdrawn", source); err != nil {
		t.Fatal("the operator's copy of the ISO could not be restored", err)
	}
	w = request(s, "POST", entries, s.admin, form)
	mustCode(t, w, 201)
	var last PXEEntry
	if err := json.Unmarshal(w.Body.Bytes(), &last); err != nil {
		t.Fatal(err)
	}
	mustCode(t, request(s, "DELETE", entries+"/"+last.ID, s.admin, nil), 200)
	restarted, err := NewServer(s.config)
	if err != nil {
		t.Fatal(err)
	}
	st = restarted.store.snapshot()
	if len(st.PXEEntries) != 0 || len(st.RetiredPXEEntries) != 2 {
		t.Fatal("retirement was not durable or deleting a draft archived nonexistent artifacts")
	}
	raw, err := os.ReadFile(restarted.store.path)
	if err != nil {
		t.Fatal(err)
	}
	var persisted map[string]json.RawMessage
	if err := json.Unmarshal(raw, &persisted); err != nil || string(persisted["pxe_entries"]) != "[]" {
		t.Fatal("release tooling did not receive an empty active inventory", err)
	}
}

func TestPXESharedISOAndLegacyMigration(t *testing.T) {
	for _, profile := range []string{"centos-7.9", "rocky-10", "ubuntu-22.04", "ubuntu-24.04", "debian-12"} {
		t.Run(profile, func(t *testing.T) {
			s, e := pxeFixture(t, profile)
			if e.Preparation.ISOPath != "iso/test.iso" {
				t.Fatal("menu did not select the original ISO")
			}
			source := filepath.Join(s.config.ISODir, e.ISO)
			before, err := os.Stat(source)
			if err != nil {
				t.Fatal(err)
			}
			if _, err := os.Stat(filepath.Join(s.config.IVentoyRoot, "iso", "ventoy-center")); !os.IsNotExist(err) {
				t.Fatal("shared menu created an extra ISO tree", err)
			}
			url := "/api/pxe/entries/" + e.ID
			mustCode(t, request(s, "POST", url+"/prepare", s.admin, nil), 200)
			mustCode(t, request(s, "POST", url+"/enabled", s.admin, map[string]bool{"enabled": false}), 200)
			after, err := os.Stat(source)
			if err != nil || !os.SameFile(before, after) || before.ModTime() != after.ModTime() {
				t.Fatal("preparing/disabling modified the source ISO", err)
			}
			// Do not silently switch an already bound legacy alias; deployment
			// must migrate both the native binding and durable preparation.
			legacy := "iso/ventoy-center/PXE-Auto/test/image.iso"
			if err := s.store.update(func(st *State) error { findPXEEntry(st, e.ID).Preparation.ISOPath = legacy; return nil }); err != nil {
				t.Fatal(err)
			}
			mustCode(t, request(s, "POST", url+"/prepare", s.admin, nil), 409)
			st := s.store.snapshot()
			if findPXEEntry(&st, e.ID).Preparation.ISOPath != legacy {
				t.Fatal("legacy preparation changed")
			}
		})
	}
}
