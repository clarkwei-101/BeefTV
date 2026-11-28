package probe

import (
	"os"
	"testing"

	"infinite-canvas/backend/internal/app"
	"infinite-canvas/backend/internal/database"
	"infinite-canvas/backend/internal/repository"
)

func TestProbeFullServerPath(t *testing.T) {
	os.Chdir("/Users/yahweh/Desktop/ai应用社/beeftv-web")
	db, err := database.Open(database.Config{Driver: "sqlite", DataDir: "/tmp/audit-C"})
	if err != nil {
		t.Fatal(err)
	}
	if err := database.ConfigurePool(db); err != nil {
		t.Fatal(err)
	}
	if err := database.MigrateLocalSchema(db); err != nil {
		t.Fatalf("migrate: %v", err)
	}
	repo := repository.New(db)
	svc := app.NewLocal(repo, "/tmp/audit-C")
	if err := svc.Close(); err != nil {
		t.Fatal(err)
	}
	t.Log("full server path OK")
}
