package sandbox

import (
	"context"
	"testing"

	"github.com/moby/moby/api/types/image"
	"github.com/stretchr/testify/require"
)

func TestDockerTemplateCatalogFallsBackToImportedCustomerImage(t *testing.T) {
	engine := newFakeDockerEngine()
	engine.imagePresent[DefaultDockerImage] = true
	engine.images = []image.Summary{{ID: "sha256:customer", RepoTags: []string{DefaultDockerImage}}}
	// The API catalog may ask for the standard template before an image has
	// been selected. It must find the shipped customer image without a pull.
	client := newDockerRemoteClientWithAPI(engine, dockerRuntimeSettings{})
	template, err := client.EnsureStandardTemplate(context.Background())
	require.NoError(t, err)
	require.Equal(t, DefaultConfig().DockerImage, template.Image)
	require.True(t, template.Standard)
	require.Equal(t, "ready", template.Status)
	templates, err := client.ListTemplates(context.Background())
	require.NoError(t, err)
	require.Len(t, templates, 1)
	require.Equal(t, template.Image, templates[0].Image)
	require.True(t, templates[0].Standard)
}
