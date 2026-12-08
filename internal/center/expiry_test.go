package center

import (
	"encoding/json"
	"os"
	"testing"
	"time"
)

func TestExpiredReadyReleasesMachineAndCredentials(t *testing.T) {
	for _, first := range []string{"create", "overview", "restart"} {
		t.Run(first, func(t *testing.T) {
			s := fixture(t)
			job := arm(t, s, createFixtureJob(t, s, "rocky", false))
			deadline := time.Now().UTC().Add(-time.Minute)
			if err := s.store.update(func(st *State) error {
				findJob(st, job.ID).Expires = deadline
				return nil
			}); err != nil {
				t.Fatal(err)
			}
			checkStored := func() {
				t.Helper()
				b, err := os.ReadFile(s.store.path)
				if err != nil {
					t.Fatal(err)
				}
				var stored State
				if err := json.Unmarshal(b, &stored); err != nil {
					t.Fatal(err)
				}
				old := findJob(&stored, job.ID)
				if old == nil || old.State != "expired" || old.Token != "" || old.Request.Password != "" || old.Request.PasswordHash != "" || old.Request.RootPasswordHash != "" || old.Request.Connection != nil {
					t.Fatal("expired grant or provisioning credentials remained in the stored snapshot")
				}
				if len(old.Events) != len(job.Events)+1 || !old.Events[len(old.Events)-1].Time.Equal(deadline) {
					t.Fatal("expiration must record one event at the original deadline")
				}
			}
			if first == "restart" {
				var err error
				s, err = NewServer(s.config)
				if err != nil {
					t.Fatal(err)
				}
			}
			if first == "overview" {
				for i := 0; i < 2; i++ {
					w := request(s, "GET", "/api/overview", s.admin, nil)
					mustCode(t, w, 200)
					var overview struct{ Jobs []Job }
					if err := json.Unmarshal(w.Body.Bytes(), &overview); err != nil || len(overview.Jobs) != 1 || overview.Jobs[0].State != "expired" {
						t.Fatalf("overview still reports a live grant: %s", w.Body.String())
					}
				}
			}
			if first != "create" {
				checkStored()
			}
			operations := request(s, "GET", "/api/operations", s.admin, nil)
			mustCode(t, operations, 200)
			var status struct {
				Active []string `json:"active_tasks"`
			}
			if err := json.Unmarshal(operations.Body.Bytes(), &status); err != nil || status.Active == nil || len(status.Active) != 0 {
				t.Fatalf("expired task still blocks operations: %s", operations.Body.String())
			}
			mustCode(t, request(s, "GET", "/api/jobs/"+job.ID+"/bundle", s.admin, nil), 409)
			mustCode(t, request(s, "POST", "/bootstrap/"+job.ID+"/event", job.Token, map[string]string{"state": "installing"}), 401)
			mustCode(t, request(s, "POST", "/api/jobs", s.admin, job.Request), 201)
			mustCode(t, request(s, "POST", "/api/jobs", s.admin, job.Request), 409)
			checkStored()
		})
	}
}

func TestReadyDeadlineDoesNotCloseClaimedJobs(t *testing.T) {
	deadline := time.Date(2026, 5, 1, 12, 0, 0, 0, time.UTC)
	for _, state := range []string{"ready", "draft", "installing", "enrolling"} {
		job := PrivateJob{Job: Job{State: state, Expires: deadline}}
		if expiredReady(&job, deadline.Add(-time.Nanosecond)) || expiredReady(&job, deadline) != (state == "ready") || expiredReady(&job, deadline.Add(time.Hour)) != (state == "ready") {
			t.Fatalf("incorrect authorization boundary for %s", state)
		}
	}
}

func TestExpiredPresetTicketRequiresNewDiscovery(t *testing.T) {
	s, entry := pxeFixture(t, "rocky-9")
	job := arm(t, s, createFixtureJob(t, s, "rocky", false))
	info := pxeTicket(t, s, entry, pxeInventory())
	if info["preset_job"] != job.ID {
		t.Fatal("fixture did not discover the authorized job")
	}
	if err := s.store.update(func(st *State) error {
		findJob(st, job.ID).Expires = time.Now().Add(-time.Minute)
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	mustCode(t, request(s, "POST", "/pxe/"+entry.ID+"/install", entry.Token, map[string]string{"ticket": info["ticket"], "disk_serial": job.Machine.DiskSerial}), 409)
	st := s.store.snapshot()
	if len(st.Jobs) != 1 || st.Jobs[0].State != "expired" {
		t.Fatal("an old preset ticket created an installation")
	}
	newTicket := pxeTicket(t, s, entry, pxeInventory())
	if newTicket["preset_job"] != "" || newTicket["ticket"] == info["ticket"] {
		t.Fatal("fresh discovery reused the expired authorization")
	}
}

// The release tool maps expired to canceled when restoring alpha.72 and older.
// Keep this test self-contained so the same state contract can run on alpha.72.
func TestRolledBackExpirationKeepsHistoryAndAllowsNewDraft(t *testing.T) {
	s := fixture(t)
	job := arm(t, s, createFixtureJob(t, s, "rocky", false))
	deadline := time.Now().UTC().Add(-time.Hour)
	if err := s.store.update(func(st *State) error {
		old := findJob(st, job.ID)
		old.Expires = deadline
		addEvent(old, "canceled", "启动授权已过期")
		event := &old.Events[len(old.Events)-1]
		event.State, event.Time = "expired", deadline
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	reopened, err := NewServer(s.config)
	if err != nil {
		t.Fatal(err)
	}
	st := reopened.store.snapshot()
	old := findJob(&st, job.ID)
	if old == nil || old.State != "canceled" || !old.Expires.Equal(deadline) || len(old.Events) != len(job.Events)+1 {
		t.Fatal("rollback lost the terminal job or its deadline")
	}
	event := old.Events[len(old.Events)-1]
	if event.State != "expired" || !event.Time.Equal(deadline) || event.Message == "" {
		t.Fatal("rollback lost the reason for closure")
	}
	mustCode(t, request(reopened, "GET", "/api/jobs/"+job.ID+"/bundle", reopened.admin, nil), 409)
	mustCode(t, request(reopened, "POST", "/bootstrap/"+job.ID+"/event", job.Token, map[string]string{"state": "installing"}), 401)
	mustCode(t, request(reopened, "POST", "/api/jobs", reopened.admin, job.Request), 201)
}
