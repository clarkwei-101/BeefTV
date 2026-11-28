package protocol

import (
	"archive/zip"
	"bytes"
	"testing"
)

func TestParsePluginPackageRejectsBareManifest(t *testing.T) {
	if _, err := ParsePluginPackage([]byte(`{"apiVersion":"beeftv.plugin/v1"}`)); err == nil {
		t.Fatal("bare JSON manifest was accepted as a plugin package")
	}
}

func TestParsePluginPackageValidatesWebEntry(t *testing.T) {
	manifest := []byte(`{
		"apiVersion":"beeftv.plugin/v1",
        "id":"ui-extension",
        "name":"UI Extension",
        "version":"1.0.0",
        "entry":"web/entry.js",
        "surfaces":["fullscreen"],
        "runtime":{"web":"sandbox"},
        "contributes":{"commands":[{"id":"ui-extension/open","label":"Open UI"}]}
    }`)
	pkg, err := ParsePluginPackage(zipPluginPackage(t, map[string][]byte{"manifest.json": manifest, "web/entry.js": []byte("self.postMessage({type:'ready'})")}))
	if err != nil {
		t.Fatal(err)
	}
	if pkg.Manifest.Entry != "web/entry.js" || len(pkg.Files["web/entry.js"]) == 0 {
		t.Fatalf("package = %#v", pkg)
	}

	missingEntry := zipPluginPackage(t, map[string][]byte{"manifest.json": manifest})
	if _, err := ParsePluginPackage(missingEntry); err == nil {
		t.Fatal("missing web entry was accepted")
	}

	forbidden := zipPluginPackage(t, map[string][]byte{"manifest.json": manifest, "web/entry.js": []byte("ready"), "server/entry.js": []byte("unsafe")})
	if _, err := ParsePluginPackage(forbidden); err == nil {
		t.Fatal("forbidden package path was accepted")
	}
}

func TestPluginPackageUsesclarkweiTVFormat(t *testing.T) {
	if PluginPackageFormat != "clarkwei.plugin/package-v1" {
		t.Fatalf("package format = %q", PluginPackageFormat)
	}
}

func TestPluginPackageUsesclarkweiTVFileExtension(t *testing.T) {
	if PluginPackageExtension != ".clarkwei-plugin" {
		t.Fatalf("package extension = %q", PluginPackageExtension)
	}
}

// 改名前的包仍然要能被识别，否则用户已安装的插件会静默消失。
func TestPluginPackageAcceptsLegacyFileExtension(t *testing.T) {
	if !HasPluginPackageExtension("demo.beeftv-plugin") {
		t.Fatal("legacy package extension was not recognised")
	}
	if !HasPluginPackageExtension("demo.clarkwei-plugin") {
		t.Fatal("canonical package extension was not recognised")
	}
	if PluginPackageStem("demo.beeftv-plugin") != "demo" || PluginPackageStem("demo.clarkwei-plugin") != "demo" {
		t.Fatal("package stem differs between the canonical and legacy extension")
	}
}

func TestValidateManifestRejectsLegacyNamespace(t *testing.T) {
	manifest := Manifest{}
	manifest.APIVersion = "legacy.plugin/v2"
	manifest.Metadata.ID = "legacy"
	manifest.Metadata.Name = "Legacy"
	manifest.Metadata.Version = "1.0.0"
	if err := ValidateManifest(manifest); err == nil {
		t.Fatal("legacy namespace was accepted")
	}
}

func zipPluginPackage(t *testing.T, files map[string][]byte) []byte {
	t.Helper()
	var buffer bytes.Buffer
	writer := zip.NewWriter(&buffer)
	for name, data := range files {
		file, err := writer.Create(name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := file.Write(data); err != nil {
			t.Fatal(err)
		}
	}
	if err := writer.Close(); err != nil {
		t.Fatal(err)
	}
	return buffer.Bytes()
}
