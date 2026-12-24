class Ethernity < Formula
  include Language::Python::Virtualenv

  desc "Secure, offline-recoverable backup system with QR-based recovery documents"
  homepage "https://github.com/MinorGlitch/ethernity"
  url "https://github.com/MinorGlitch/ethernity/archive/refs/tags/v0.9.1.tar.gz"
  sha256 "9efc1b94b7c8736505359143dee5ffa0e4b641fadcbdc2d8f5a96c13d97457c5"
  license "GPL-3.0-or-later"

  livecheck do
    url :stable
    strategy :github_latest
  end

  depends_on "python@3.13"

  # @locked-python-resources@

  def install
    venv = virtualenv_create(libexec, "python3.13")

    wheels, sources = resources.partition { |resource| resource.url&.end_with?(".whl") }
    wheel_paths = wheels.map do |resource|
      # `fetch` takes a download lock, which Homebrew's macOS sandbox blocks during a build.
      resource.stage(buildpath)
      (buildpath/resource.downloader.basename).to_s
    end
    # A multiline requirements string installs all local wheels in one pip process.
    venv.pip_install wheel_paths.join("\n") unless wheel_paths.empty?
    sources.each do |resource|
      resource.stage do
        venv.pip_install Pathname.pwd
      end
    end

    if OS.linux?
      # Homebrew adds its library path only to files that have an RPATH. Pillow's libpng has none
      # and would use the system zlib.
      libexec.glob("lib/python*/site-packages/pillow.libs/libpng*.so*").each do |library|
        system "patchelf", "--set-rpath", "$ORIGIN", library
      end
    end

    venv.pip_install_and_link buildpath
    smoke_dir = buildpath/"tests/fixtures/v1_2/extension_golden/base64/gzip_replacement_chain/chain"
    smoke_root = smoke_dir/"qr_document.pdf"
    smoke_extension = Dir[smoke_dir/"extensions/01/qr_document-01-*.pdf"].first
    odie "missing extension smoke fixture" if smoke_extension.nil?
    (pkgshare/"smoke").install smoke_root => "extension-root.pdf"
    (pkgshare/"smoke").install smoke_extension => "extension-01.pdf"
  end

  test do
    assert_match "Usage", shell_output("#{bin}/ethernity --help")
    system bin/"ethernity", "run", "restore",
      "--scan", pkgshare/"smoke/extension-root.pdf",
      "--scan", pkgshare/"smoke/extension-01.pdf",
      "--passphrase", "stable-v1_2-extension-passphrase",
      "--output", testpath/"recovered",
      "--yes"
    assert_path_exists testpath/"recovered"
  end
end
