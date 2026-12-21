package center

import (
	"bytes"
	"context"
	"crypto/md5"
	"crypto/sha1"
	"crypto/sha256"
	"crypto/sha512"
	"encoding/hex"
	"errors"
	"fmt"
	"hash"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
)

var installerOrigins = map[string]string{
	"ubuntu":          "https://archive.ubuntu.com/ubuntu/",
	"ubuntu-security": "https://security.ubuntu.com/ubuntu/",
	"ubuntu-archive":  "https://old-releases.ubuntu.com/ubuntu/",
	"debian":          "https://deb.debian.org/debian/",
	"debian-security": "https://deb.debian.org/debian-security/",
	"debian-archive":  "https://archive.debian.org/debian/",
}

const installerObjectLimit = 256 << 20
const installerDownloadTimeout = 10 * time.Minute
const installerMetadataTTL = 10 * time.Minute
const installerMetadataFallbackAge = 48 * time.Hour
const installerMetadataRefreshTimeout = 15 * time.Second

type cacheFlight struct {
	done     chan struct{}
	result   cacheResult // published by closing done
	temp     string
	reserved int64
}

type cacheResult struct {
	code    int
	message string
	stale   bool
}

type cacheReadPin struct {
	readers int
	retired bool
	size    int64
}

var cacheObjectRE = regexp.MustCompile(`^[a-f0-9]{64}\.data$`)
var cacheTempRE = regexp.MustCompile(`^\.download-(?:([1-9][0-9]*)-)?[0-9]+$`)

func (s *Server) cacheRenderSettings(d *renderData) {
	s.cacheRenderSettingsAt(d, false)
}

func (s *Server) installerCacheEndpoint(ipv6 bool) *url.URL {
	if s.config.InstallerCacheDir == "" || s.config.InstallerCacheURL == "" {
		return nil
	}
	u, err := url.Parse(s.config.InstallerCacheURL)
	if err != nil {
		return nil
	}
	if ipv6 {
		origin, err := url.Parse(s.config.PXEIPv6URL)
		if err != nil || origin.Hostname() == "" {
			return nil
		}
		u.Host = net.JoinHostPort(origin.Hostname(), u.Port())
	}
	u.Path = "/installer-cache"
	return u
}

func (s *Server) cacheRenderSettingsAt(d *renderData, ipv6 bool) {
	u := s.installerCacheEndpoint(ipv6)
	if u == nil {
		return
	}
	d.InstallerCache = u.String()
	d.CacheHost = u.Host
	d.CacheDirectory = u.Path + "/debian"
	if d.Target.Archived {
		d.CacheDirectory += "-archive"
	}
	if alt := s.installerCacheEndpoint(!ipv6); alt != nil {
		d.AltInstallerCache = alt.String()
	}
}

func installerUpstream(origin, name string) (string, error) {
	base, ok := installerOrigins[origin]
	if !ok || name == "" || path.Clean(name) != name || strings.ContainsAny(name, "\\%?#\x00\r\n") || strings.HasPrefix(name, "/") ||
		!(strings.HasPrefix(name, "dists/") || strings.HasPrefix(name, "pool/")) {
		return "", errors.New("unsupported repository path")
	}
	return base + name, nil
}

func installerHTTPClient() *http.Client {
	return &http.Client{Timeout: installerDownloadTimeout, CheckRedirect: func(r *http.Request, via []*http.Request) error {
		if len(via) >= 4 {
			return errors.New("too many repository redirects")
		}
		// Repository aliases may redirect between the official allowlisted hosts.
		if r.URL.Scheme != "https" || r.URL.User != nil || r.URL.Port() != "" {
			return errors.New("unsafe repository redirect")
		}
		for _, raw := range installerOrigins {
			u, _ := url.Parse(raw)
			if r.URL.Host == u.Host {
				return nil
			}
		}
		return errors.New("repository redirect outside allowlist")
	}}
}

func (s *Server) cacheLimit() int64 {
	if s.config.InstallerCacheMaxBytes > 0 {
		return s.config.InstallerCacheMaxBytes
	}
	return 8 << 30
}

type cacheFile struct {
	name     string
	size     int64
	modified time.Time
}

func cacheDirectory(dir string, create bool) error {
	if create {
		if err := os.MkdirAll(dir, 0700); err != nil {
			return err
		}
	}
	st, err := os.Lstat(dir)
	if err != nil {
		return err
	}
	if !st.IsDir() || st.Mode()&os.ModeSymlink != 0 {
		return errors.New("invalid cache directory")
	}
	return nil
}

// New temporaries include the writer PID. With legacy names there is no
// owner to check, so give the old ten-minute transfer deadline a grace period.
func abandonedCacheTemp(owner string, modified time.Time) bool {
	if owner == "" {
		return time.Since(modified) > installerDownloadTimeout+5*time.Minute
	}
	pid, err := strconv.Atoi(owner)
	if err != nil || pid == os.Getpid() {
		return false
	}
	proc, err := os.FindProcess(pid)
	if err != nil {
		// On Windows an unused PID returns ERROR_INVALID_PARAMETER. A
		// permission error is not evidence that the process has exited.
		return errors.Is(err, os.ErrProcessDone) || (runtime.GOOS == "windows" && errors.Is(err, syscall.Errno(87)))
	}
	defer proc.Release()
	if runtime.GOOS == "windows" {
		return false
	}
	return errors.Is(proc.Signal(syscall.Signal(0)), os.ErrProcessDone)
}

// Logical bytes include every owned object and any temporary not already
// represented by a live reservation. Unknown files and links are left alone.
func cacheInventory(dir string, flights map[string]*cacheFlight, recoverTemps bool) ([]cacheFile, int64, error) {
	if dir == "" {
		return nil, 0, nil
	}
	if err := cacheDirectory(dir, false); err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil, 0, nil
		}
		return nil, 0, err
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, 0, err
	}
	active := make(map[string]bool, len(flights))
	for _, flight := range flights {
		active[flight.temp] = true
	}
	var files []cacheFile
	var total int64
	for _, e := range entries {
		if !e.Type().IsRegular() || active[e.Name()] {
			continue
		}
		object := cacheObjectRE.MatchString(e.Name())
		temp := cacheTempRE.FindStringSubmatch(e.Name())
		if !object && temp == nil {
			continue
		}
		st, err := e.Info()
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			return nil, 0, err
		}
		if object {
			files = append(files, cacheFile{e.Name(), st.Size(), st.ModTime()})
		} else if recoverTemps && abandonedCacheTemp(temp[1], st.ModTime()) {
			if err := os.Remove(filepath.Join(dir, e.Name())); err == nil || errors.Is(err, os.ErrNotExist) {
				continue
			}
		}
		total += st.Size()
	}
	sort.Slice(files, func(i, j int) bool { return files[i].modified.Before(files[j].modified) })
	return files, total, nil
}

func (s *Server) installerCacheStatus(w http.ResponseWriter, r *http.Request) {
	s.cacheMu.Lock()
	_, total, err := cacheInventory(s.config.InstallerCacheDir, s.cacheFlights, false)
	status := map[string]any{"enabled": s.config.InstallerCacheDir != "", "bytes": total + s.cacheHeld, "max_bytes": s.cacheLimit(), "origins": installerOrigins, "package_signatures": "verified by the original package manager", "metadata_ttl_seconds": 600, "rpm_installation": "EL installers use their local DVD repositories", "concurrency": s.cacheConcurrency(), "active_downloads": len(s.cacheFlights), "reserved_bytes": s.cacheReserved, "hits": s.cacheHits, "downloads": s.cacheDownloads, "failures": s.cacheFailures, "statistics_since": "process start"}
	s.cacheMu.Unlock()
	if err != nil {
		fail(w, 500, "无法读取缓存目录")
		return
	}
	status["warm_evidence"] = s.cacheWarmEvidence()
	respond(w, 200, status)
}

func (s *Server) cacheConcurrency() int {
	if s.config.InstallerCacheConcurrency > 0 {
		return s.config.InstallerCacheConcurrency
	}
	return 4
}

type cacheDigest struct {
	newHash func() hash.Hash
	want    []byte
}

func installerObjectDigest(name string) (cacheDigest, error) {
	parts := strings.Split(name, "/")
	n := len(parts)
	if n < 3 || parts[n-3] != "by-hash" {
		return cacheDigest{}, nil
	}
	var newHash func() hash.Hash
	switch strings.ToUpper(parts[n-2]) {
	case "MD5SUM":
		newHash = md5.New
	case "SHA1":
		newHash = sha1.New
	case "SHA256":
		newHash = sha256.New
	case "SHA512":
		newHash = sha512.New
	default:
		// Other repository hash families retain normal APT verification.
		return cacheDigest{}, nil
	}
	want, err := hex.DecodeString(parts[n-1])
	if err != nil || len(want) != newHash().Size() {
		return cacheDigest{}, errors.New("invalid by-hash digest")
	}
	return cacheDigest{newHash, want}, nil
}

func (digest cacheDigest) check(f *os.File) (bool, error) {
	if digest.newHash == nil {
		return true, nil
	}
	h := digest.newHash()
	if _, err := io.Copy(h, f); err != nil {
		return false, err
	}
	_, err := f.Seek(0, io.SeekStart)
	return bytes.Equal(h.Sum(nil), digest.want), err
}

type cacheStream struct {
	file *os.File
	info os.FileInfo
	pin  *cacheReadPin
	key  string
	tag  string
}

func (s *Server) openCache(key string, immutable, allowStale bool) *cacheStream {
	s.cacheMu.Lock()
	defer s.cacheMu.Unlock()
	f, err := safeOpen(s.config.InstallerCacheDir, key, ".data")
	if err != nil {
		return nil
	}
	st, err := f.Stat()
	if err != nil {
		f.Close()
		return nil
	}
	tag := "HIT"
	if age := time.Since(st.ModTime()); !immutable && age > installerMetadataTTL {
		if !allowStale || age > installerMetadataFallbackAge {
			f.Close()
			return nil
		}
		tag = "STALE"
	}
	if s.cacheReaders == nil {
		s.cacheReaders = make(map[string]*cacheReadPin)
	}
	pin := s.cacheReaders[key]
	if pin == nil {
		pin = &cacheReadPin{size: st.Size()}
		s.cacheReaders[key] = pin
	}
	pin.readers++
	return &cacheStream{f, st, pin, key, tag}
}

func (s *Server) closeCache(stream *cacheStream) {
	stream.file.Close()
	s.cacheMu.Lock()
	defer s.cacheMu.Unlock()
	pin := stream.pin
	pin.readers--
	if pin.readers == 0 {
		if pin.retired {
			s.cacheHeld -= pin.size
		} else {
			delete(s.cacheReaders, stream.key)
		}
	}
}

// Evict only the version actually inspected, and never an object still being
// served. On Unix unlinking an open file would hide its bytes from the quota.
func (s *Server) evictCacheVersion(key string, inspected os.FileInfo) error {
	s.cacheMu.Lock()
	defer s.cacheMu.Unlock()
	p := filepath.Join(s.config.InstallerCacheDir, key)
	st, err := os.Lstat(p)
	if err != nil {
		return err
	}
	if s.cacheReaders[key] != nil || !st.Mode().IsRegular() || !os.SameFile(st, inspected) {
		return errors.New("cache object busy or replaced")
	}
	return os.Remove(p)
}

func (s *Server) verifiedCache(key string, immutable, stale bool, digest cacheDigest) *cacheStream {
	stream := s.openCache(key, immutable, stale)
	if stream != nil {
		ok, err := digest.check(stream.file)
		if err == nil && ok {
			return stream
		}
		s.closeCache(stream)
		if err == nil {
			_ = s.evictCacheVersion(key, stream.info)
		}
	}
	return nil
}

func (s *Server) sendCache(w http.ResponseWriter, r *http.Request, name string, stream *cacheStream) {
	defer s.closeCache(stream)
	s.cacheMu.Lock()
	s.cacheHits++
	s.cacheMu.Unlock()
	w.Header().Set("X-Ventoy-Cache", stream.tag)
	w.Header().Set("Content-Type", "application/octet-stream")
	http.ServeContent(w, r, path.Base(name), stream.info.ModTime(), stream.file)
}

func (s *Server) verifyInstallerCacheObject(w http.ResponseWriter, r *http.Request) {
	var req struct{ Origin, Path, SHA256 string }
	if !decode(w, r, &req) {
		return
	}
	upstream, pathErr := installerUpstream(req.Origin, req.Path)
	want, err := hex.DecodeString(req.SHA256)
	if pathErr != nil || err != nil || len(want) != sha256.Size {
		fail(w, 400, "请提供仓库路径和来自已签名索引的 SHA-256")
		return
	}
	if s.config.InstallerCacheDir == "" || cacheDirectory(s.config.InstallerCacheDir, false) != nil {
		fail(w, 404, "缓存目录不可用")
		return
	}
	key := fmt.Sprintf("%x.data", sha256.Sum256([]byte(upstream)))
	stream := s.openCache(key, true, false)
	if stream == nil {
		fail(w, 404, "对象不在缓存中")
		return
	}
	ok, err := (cacheDigest{sha256.New, want}).check(stream.file)
	s.closeCache(stream)
	if err != nil {
		fail(w, 500, "读取缓存对象失败")
		return
	}
	if !ok {
		if err := s.evictCacheVersion(key, stream.info); err != nil {
			fail(w, 409, "缓存对象正在读取或已经更换，请重试")
			return
		}
	}
	respond(w, 200, map[string]bool{"verified": ok, "evicted": !ok})
}

func (s *Server) reserveCache(flight *cacheFlight, allocation int64) (*os.File, cacheResult) {
	s.cacheMu.Lock()
	defer s.cacheMu.Unlock()
	if allocation > s.cacheLimit()-s.cacheReserved {
		return nil, cacheResult{503, "其他下载已预留缓存空间，请重试", true}
	}
	dir := s.config.InstallerCacheDir
	files, used, err := cacheInventory(dir, s.cacheFlights, true)
	if err != nil {
		return nil, cacheResult{500, "无法读取缓存目录", false}
	}
	freeForObjects := s.cacheLimit() - s.cacheReserved - allocation - s.cacheHeld
	candidates := files[:0]
	required := used
	for _, old := range files {
		// The old version of a refreshing object stays on disk together
		// with the complete temporary replacement until publication.
		if s.cacheFlights[old.name] != nil || s.cacheReaders[old.name] != nil {
			continue
		}
		candidates = append(candidates, old)
		required -= old.size
	}
	// Preserve offline hits if even evicting every candidate cannot fit
	// the download alongside the in-use files.
	if required > freeForObjects {
		return nil, cacheResult{507, "缓存空间不足", true}
	}
	for _, old := range candidates {
		if used <= freeForObjects {
			break
		}
		if os.Remove(filepath.Join(dir, old.name)) == nil {
			used -= old.size
		}
	}
	if used > freeForObjects {
		return nil, cacheResult{507, "缓存空间不足", true}
	}
	tmp, err := os.CreateTemp(dir, fmt.Sprintf(".download-%d-", os.Getpid()))
	if err != nil {
		return nil, cacheResult{507, "缓存空间不足", true}
	}
	flight.temp = filepath.Base(tmp.Name())
	flight.reserved = allocation
	s.cacheReserved += allocation
	return tmp, cacheResult{}
}

func (s *Server) publishCache(key, temp string, flight *cacheFlight) cacheResult {
	s.cacheMu.Lock()
	defer s.cacheMu.Unlock()
	replaced, err := replaceSnapshot(temp, filepath.Join(s.config.InstallerCacheDir, key))
	if replaced {
		// A replaced file can still occupy storage while an older client
		// streams it. Its last reader releases these bytes.
		if pin := s.cacheReaders[key]; pin != nil {
			pin.retired = true
			s.cacheHeld += pin.size
			delete(s.cacheReaders, key)
		}
		s.cacheReserved -= flight.reserved
		flight.reserved = 0
		flight.temp = ""
	}
	if err != nil {
		if !replaced && s.cacheReaders[key] != nil {
			return cacheResult{503, "旧缓存仍在读取，请重试", true}
		}
		return cacheResult{500, "缓存发布失败", false}
	}
	return cacheResult{}
}

func (s *Server) fetchInstallerObject(r *http.Request, upstream, key string, immutable bool, digest cacheDigest, flight *cacheFlight) cacheResult {
	timeout := installerDownloadTimeout
	if !immutable {
		if st, err := os.Lstat(filepath.Join(s.config.InstallerCacheDir, key)); err == nil && st.Mode().IsRegular() && time.Since(st.ModTime()) <= installerMetadataFallbackAge {
			timeout = installerMetadataRefreshTimeout
		}
	}
	ctx, cancel := context.WithTimeout(r.Context(), timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, upstream, nil)
	if err != nil {
		return cacheResult{400, "不支持的镜像源路径", false}
	}
	client := s.cacheClient
	if client == nil {
		client = installerHTTPClient()
	}
	res, err := client.Do(req)
	if err != nil {
		return cacheResult{502, "软件源暂时不可达；已缓存的软件包仍可读取", true}
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		if res.StatusCode == http.StatusNotFound {
			return cacheResult{404, "软件源未提供该文件", false}
		}
		return cacheResult{502, "软件源未提供该文件", res.StatusCode == 429 || res.StatusCode >= 500}
	}
	limit := min(int64(installerObjectLimit), s.cacheLimit())
	if res.ContentLength > limit {
		return cacheResult{413, "依赖文件超过缓存对象上限", false}
	}
	allocation := res.ContentLength
	if allocation < 0 {
		allocation = limit
	}
	tmp, result := s.reserveCache(flight, allocation)
	if tmp == nil {
		return result
	}
	defer os.Remove(tmp.Name())
	var target io.Writer = tmp
	var h hash.Hash
	if digest.newHash != nil {
		h = digest.newHash()
		target = io.MultiWriter(tmp, h)
	}
	n, copyErr := io.Copy(target, io.LimitReader(res.Body, allocation))
	// Probe the extra byte in memory so even an oversized chunked response
	// cannot write a byte beyond its disk reservation.
	if copyErr == nil && n == allocation {
		var probe [1]byte
		if _, err := io.ReadFull(res.Body, probe[:]); err != io.EOF {
			copyErr = errors.New("unexpected repository body length")
		}
	}
	syncErr := tmp.Sync()
	closeErr := tmp.Close()
	if syncErr != nil || closeErr != nil {
		return cacheResult{507, "缓存写入失败", true}
	}
	if copyErr != nil || (res.ContentLength >= 0 && n != res.ContentLength) {
		return cacheResult{502, "依赖下载不完整；未发布缓存文件", true}
	}
	if h != nil && !bytes.Equal(h.Sum(nil), digest.want) {
		return cacheResult{502, "依赖内容与仓库路径摘要不匹配", false}
	}
	return s.publishCache(key, tmp.Name(), flight)
}

func sendCacheFailure(w http.ResponseWriter, result cacheResult) {
	if result.code == 503 {
		w.Header().Set("Retry-After", "2")
	}
	fail(w, result.code, result.message)
}

func (s *Server) installerCache(w http.ResponseWriter, r *http.Request) {
	dir := s.config.InstallerCacheDir
	if dir == "" {
		fail(w, 503, "安装依赖缓存未启用")
		return
	}
	name := r.PathValue("path")
	upstream, err := installerUpstream(r.PathValue("origin"), name)
	digest, hashErr := installerObjectDigest(name)
	if err != nil || hashErr != nil || r.URL.RawQuery != "" {
		fail(w, 400, "不支持的镜像源路径")
		return
	}
	if err := cacheDirectory(dir, true); err != nil {
		fail(w, 500, "无法建立缓存")
		return
	}
	key := fmt.Sprintf("%x.data", sha256.Sum256([]byte(upstream)))
	immutable := strings.HasPrefix(name, "pool/") || strings.Contains(name, "/by-hash/")
	if stream := s.verifiedCache(key, immutable, false, digest); stream != nil {
		s.sendCache(w, r, name, stream)
		return
	}
	wait := time.NewTimer(5 * time.Minute)
	defer wait.Stop()
	poll := time.NewTicker(100 * time.Millisecond)
	defer poll.Stop()
	for {
		s.cacheMu.Lock()
		flight := s.cacheFlights[key]
		if flight == nil && len(s.cacheFlights) < s.cacheConcurrency() {
			if s.cacheFlights == nil {
				s.cacheFlights = make(map[string]*cacheFlight)
			}
			flight = &cacheFlight{done: make(chan struct{})}
			s.cacheFlights[key] = flight
			s.cacheMu.Unlock()
			// Close the miss/acquire race before contacting the upstream.
			stream := s.verifiedCache(key, immutable, false, digest)
			var result cacheResult
			downloaded := false
			if stream == nil {
				result = s.fetchInstallerObject(r, upstream, key, immutable, digest, flight)
				downloaded = result.code == 0
				result.stale = result.stale && !immutable && r.Context().Err() == nil
				if downloaded || result.stale {
					// A new by-hash object was verified before publication.
					// Fallback only applies to mutable metadata.
					stream = s.openCache(key, immutable, result.stale)
				}
				if result.code == 0 && stream == nil {
					result = cacheResult{500, "缓存读取失败", false}
				}
			}
			// Pin the published file, then release capacity before a slow
			// downstream response starts. Waiters see the leader's outcome.
			s.cacheMu.Lock()
			flight.result = result
			delete(s.cacheFlights, key)
			s.cacheReserved -= flight.reserved
			if downloaded {
				s.cacheDownloads++
			} else if result.code != 0 {
				s.cacheFailures++
			}
			close(flight.done)
			s.cacheMu.Unlock()
			if stream != nil {
				s.sendCache(w, r, name, stream)
			} else {
				sendCacheFailure(w, result)
			}
			return
		}
		s.cacheMu.Unlock()
		var done <-chan struct{}
		var tick <-chan time.Time
		if flight != nil {
			done = flight.done
		} else {
			tick = poll.C
		}
		select {
		case <-r.Context().Done():
			return
		case <-wait.C:
			sendCacheFailure(w, cacheResult{503, "缓存正在下载其他依赖，请重试", false})
			return
		case <-done:
			result := flight.result
			if result.stale {
				if stream := s.verifiedCache(key, immutable, true, digest); stream != nil {
					s.sendCache(w, r, name, stream)
					return
				}
			}
			if result.code != 0 {
				sendCacheFailure(w, result)
				return
			}
			// A successful object may have been evicted before this waiter
			// opened it. Rejoin the cache lookup in that case.
		case <-tick:
		}
		if stream := s.verifiedCache(key, immutable, false, digest); stream != nil {
			s.sendCache(w, r, name, stream)
			return
		}
	}
}
