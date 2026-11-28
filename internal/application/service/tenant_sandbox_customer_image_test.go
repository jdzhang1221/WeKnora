package service

import (
	"context"
	"testing"

	"github.com/Tencent/WeKnora/internal/sandbox"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
)

func TestQueryTemplatesDockerUsesCustomerDefaultAndKeepsExplicitImage(t *testing.T) {
	sandbox.ClearDockerBackendEnabledOverride()
	t.Cleanup(sandbox.ClearDockerBackendEnabledOverride)
	t.Setenv(sandbox.DockerBackendEnabledEnv, "true")
	t.Setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
	for _, input := range []string{"", "wechatopenai/weknora-sandbox:main", "team/sandbox:custom"} {
		t.Run(input, func(t *testing.T) {
			want := input
			if want == "" {
				want = sandbox.DefaultDockerImage
			}
			client := &stubProviderClient{ensured: &sandbox.RemoteTemplate{
				ID: want, Name: want, Image: want, Status: "ready", Standard: true,
			}}
			svc := newTestConfigService(t, &fakeConfigRepo{}, client, stubAgentRepo{})
			svc.newClient = func(cfg *sandbox.Config) (sandbox.ConfigSandboxClient, error) {
				require.Equal(t, want, cfg.DockerImage)
				return client, nil
			}
			result, err := svc.QueryTemplates(context.Background(), 7, SandboxTemplateQueryInput{
				Config:         &types.TenantSandboxConfig{SandboxType: "docker", Docker: &types.DockerSandboxConfig{Image: input}},
				EnsureStandard: true,
			})
			require.NoError(t, err)
			require.Equal(t, want, result.StandardTemplateID)
		})
	}
}
