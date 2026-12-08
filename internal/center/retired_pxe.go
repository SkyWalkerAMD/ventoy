package center

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"reflect"
)

const retiredPXEArchiveName = "retired-pxe-entries.json"

// The release tool leaves this public inventory alongside state.json before
// starting a controller whose state writer drops the retired entries field.
// Keep the archive for subsequent downgrades and never use it to create a
// replacement state when the authoritative active inventory is missing.
func restoreRetiredPXEEntries(dir string, st *State) (bool, error) {
	var archive struct {
		Schema  int               `json:"schema"`
		Entries []RetiredPXEEntry `json:"entries"`
	}
	info, err := os.Lstat(filepath.Join(dir, retiredPXEArchiveName))
	if err == nil {
		if !info.Mode().IsRegular() {
			return false, errors.New("retired PXE archive must be a regular file")
		}
		f, err := safeOpen(dir, retiredPXEArchiveName, ".json")
		if err != nil {
			return false, err
		}
		defer f.Close()
		opened, err := f.Stat()
		if err != nil || !os.SameFile(info, opened) {
			return false, errors.New("retired PXE archive changed while opening")
		}
		decoder := json.NewDecoder(f)
		decoder.DisallowUnknownFields()
		if err := decoder.Decode(&archive); err != nil {
			return false, fmt.Errorf("invalid retired PXE archive: %w", err)
		}
		if archive.Schema != 1 || archive.Entries == nil || decoder.Decode(new(json.RawMessage)) != io.EOF {
			return false, errors.New("invalid retired PXE archive schema or entries")
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return false, err
	}
	if len(st.RetiredPXEEntries) == 0 && len(archive.Entries) == 0 {
		return false, nil
	}

	active := make(map[string]bool, len(st.PXEEntries))
	for _, e := range st.PXEEntries {
		active[e.ID] = true
	}
	var merged []RetiredPXEEntry
	seen := make(map[string]int)
	for _, entries := range [][]RetiredPXEEntry{st.RetiredPXEEntries, archive.Entries} {
		for _, e := range entries {
			if !jobIDRE.MatchString(e.ID) || e.Preparation == nil || e.RetiredAt.IsZero() || e.Enabled {
				return false, errors.New("invalid retired PXE entry")
			}
			if active[e.ID] {
				return false, fmt.Errorf("retired PXE entry is also active: %s", e.ID)
			}
			if index, exists := seen[e.ID]; exists {
				if !reflect.DeepEqual(merged[index], e) {
					return false, fmt.Errorf("conflicting retired PXE records for %s", e.ID)
				}
				continue
			}
			seen[e.ID] = len(merged)
			merged = append(merged, e)
		}
	}
	if reflect.DeepEqual(st.RetiredPXEEntries, merged) {
		return false, nil
	}
	st.RetiredPXEEntries = merged
	return true, nil
}
