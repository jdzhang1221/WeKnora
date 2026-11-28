// Package build holds compile-time-injected build metadata.
//
// Values are set via -ldflags="-X github.com/Tencent/WeKnora/cli/internal/build.Version=..." at link time;
// the Makefile's `version` target wires them up.
package build

import "strings"

var (
	Version = "dev"
	Commit  = "none"
	Date    = "unknown"
	// CommandName and ProductName allow customer binaries to retain the same
	// protocol while exposing their own command and product names.
	CommandName = "weknora"
	ProductName = "WeKnora"
)

// DisplayText applies the build's product name to human-readable help.
func DisplayText(text string) string {
	text = strings.ReplaceAll(text, "WeKnora", ProductName)
	if CommandName != "weknora" {
		text = strings.ReplaceAll(text, "weknora ", CommandName+" ")
	}
	return text
}

// Info returns a snapshot of the build metadata.
func Info() (version, commit, date string) {
	return Version, Commit, Date
}
