using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;
using System.Diagnostics;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Drawing.Drawing2D;

namespace UnifiedTools;

public sealed class MainForm : Form
{
    private readonly Panel sidebar = new();
    private readonly Panel content = new();
    private readonly Panel header = new();
    private readonly WebView2 web = new();
    private readonly Label pageTitle = new();
    private readonly string assetsPath;
    private bool webReady;

    private static readonly Color Ink = Color.FromArgb(30, 41, 59);
    private static readonly Color Muted = Color.FromArgb(112, 125, 145);
    private static readonly Color Accent = Color.FromArgb(79, 70, 229);
    private static readonly Color Canvas = Color.FromArgb(245, 247, 251);

    public MainForm()
    {
        Text = "סטודיו עברי";
        MinimumSize = new Size(1050, 680);
        Size = new Size(1440, 900);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Canvas;
        Font = new Font("Segoe UI", 10F);
        RightToLeft = RightToLeft.Yes;
        RightToLeftLayout = true;

        assetsPath = PrepareAssets();
        BuildShell();
        Shown += async (_, _) => await InitializeWebView();
    }


    private static string PrepareAssets()
    {
        const string resourceName = "StudioIvri.Assets.bundle.zip";
        var root = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "StudioIvri");
        var destination = Path.Combine(root, "Assets");
        var marker = Path.Combine(destination, ".bundle-sha256");

        using var resource = typeof(MainForm).Assembly.GetManifestResourceStream(resourceName);
        if (resource is null)
        {
            var developmentAssets = Path.Combine(AppContext.BaseDirectory, "Assets");
            if (Directory.Exists(developmentAssets)) return developmentAssets;
            throw new InvalidOperationException("The embedded application assets are missing.");
        }

        using var memory = new MemoryStream();
        resource.CopyTo(memory);
        var hash = Convert.ToHexString(SHA256.HashData(memory.ToArray()));
        if (File.Exists(marker) && File.ReadAllText(marker) == hash &&
            File.Exists(Path.Combine(destination, "book.html")))
            return destination;

        Directory.CreateDirectory(root);
        var staging = Path.Combine(root, "Assets.new");
        if (Directory.Exists(staging)) Directory.Delete(staging, true);
        Directory.CreateDirectory(staging);
        memory.Position = 0;
        ZipFile.ExtractToDirectory(memory, staging);

        File.WriteAllText(Path.Combine(staging, ".bundle-sha256"), hash);
        if (Directory.Exists(destination)) Directory.Delete(destination, true);
        Directory.Move(staging, destination);
        return destination;
    }

    private void BuildShell()
    {
        sidebar.Dock = DockStyle.Right;
        sidebar.Width = 245;
        sidebar.BackColor = Color.FromArgb(21, 30, 49);
        sidebar.Padding = new Padding(16, 20, 16, 18);
        Controls.Add(sidebar);

        var brand = new Label {
            Text = "✦  סטודיו עברי",
            ForeColor = Color.White, Font = new Font("Segoe UI", 18, FontStyle.Bold),
            Dock = DockStyle.Top, Height = 58, TextAlign = ContentAlignment.MiddleRight
        };
        sidebar.Controls.Add(brand);

        var sub = new Label {
            Text = "סביבת עבודה ליצירה ועריכת גופנים",
            ForeColor = Color.FromArgb(163, 174, 196), Dock = DockStyle.Top,
            Height = 42, TextAlign = ContentAlignment.TopRight, Font = new Font("Segoe UI", 9)
        };
        sidebar.Controls.Add(sub);

        AddNav("⌂", "ראשי", () => ShowHome());
        AddNav("▤", "עורך הספר", () => OpenTool("book.html", "עורך הספר"));
        AddNav("◌", "העברת ניקוד", () => OpenTool("nikud-transfer_V3.html", "העברת ניקוד"));
        AddNav("א", "עורך גליפים וגופנים", () => OpenTool("glyph-editor.html", "עורך גליפים וגופנים"));

        var footer = new Label {
            Text = "סביבת עבודה · Windows",
            ForeColor = Color.FromArgb(137, 151, 176), Dock = DockStyle.Bottom,
            Height = 34, TextAlign = ContentAlignment.MiddleCenter, Font = new Font("Segoe UI", 8.5F)
        };
        sidebar.Controls.Add(footer);

        content.Dock = DockStyle.Fill;
        content.Padding = new Padding(28, 20, 28, 24);
        content.BackColor = Canvas;
        Controls.Add(content);

        header.Dock = DockStyle.Top;
        header.Height = 70;
        header.BackColor = Canvas;
        content.Controls.Add(header);

        pageTitle.Dock = DockStyle.Right;
        pageTitle.Width = 500;
        pageTitle.TextAlign = ContentAlignment.MiddleRight;
        pageTitle.Font = new Font("Segoe UI", 21, FontStyle.Bold);
        pageTitle.ForeColor = Ink;
        header.Controls.Add(pageTitle);

        web.Dock = DockStyle.Fill;
        web.Visible = false;
        content.Controls.Add(web);
        web.BringToFront();
        header.BringToFront();
        ShowHome();
    }

    private void AddNav(string icon, string label, Action action)
    {
        var button = new Button {
            Text = $"{icon}     {label}", Dock = DockStyle.Top, Height = 54,
            FlatStyle = FlatStyle.Flat, ForeColor = Color.FromArgb(226, 232, 244),
            BackColor = Color.FromArgb(21, 30, 49), TextAlign = ContentAlignment.MiddleRight,
            Font = new Font("Segoe UI", 10.5F), Padding = new Padding(8, 0, 12, 0),
            Cursor = Cursors.Hand
        };
        button.FlatAppearance.BorderSize = 0;
        button.FlatAppearance.MouseOverBackColor = Color.FromArgb(42, 54, 80);
        button.Click += (_, _) => action();
        sidebar.Controls.Add(button);
        sidebar.Controls.SetChildIndex(button, 2);
    }

    private void ShowHome()
    {
        pageTitle.Text = "סביבת העבודה שלך";
        web.Visible = false;
        foreach (Control c in content.Controls.OfType<Panel>().Where(p => p != header).ToArray()) content.Controls.Remove(c);
        var home = new Panel { Dock = DockStyle.Fill, BackColor = Canvas, Padding = new Padding(0, 18, 0, 0) };
        content.Controls.Add(home);
        home.BringToFront();
        header.BringToFront();

        var welcome = new Label {
            Text = "כל הכלים שלך. במקום אחד.",
            Font = new Font("Segoe UI", 25, FontStyle.Bold), ForeColor = Ink,
            Dock = DockStyle.Top, Height = 66, TextAlign = ContentAlignment.MiddleRight
        };
        home.Controls.Add(welcome);
        var description = new Label {
            Text = "בחר כלי כדי להתחיל לעבוד. הקבצים נשמרים במחשב שלך.",
            Font = new Font("Segoe UI", 11), ForeColor = Muted, Dock = DockStyle.Top,
            Height = 44, TextAlign = ContentAlignment.TopRight
        };
        home.Controls.Add(description);

        var cards = new FlowLayoutPanel {
            Dock = DockStyle.Top, Height = 250, FlowDirection = FlowDirection.RightToLeft,
            WrapContents = true, Padding = new Padding(0, 12, 0, 0), BackColor = Canvas
        };
        home.Controls.Add(cards);
        cards.Controls.Add(MakeCard("עורך הספר", "עימוד, עריכת טקסט, ניקוד וכלי עבודה לספרים.", "פתיחת העורך", () => OpenTool("book.html", "עורך הספר"), Color.FromArgb(79,70,229)));
        cards.Controls.Add(MakeCard("העברת ניקוד", "העברת ניקוד בין גופנים וכלי בדיקה ותיקון.", "פתיחת הכלי", () => OpenTool("nikud-transfer_V3.html", "העברת ניקוד"), Color.FromArgb(13,148,136)));
        cards.Controls.Add(MakeCard("עורך גליפים וגופנים", "טעינת גופני TTF, עריכת עוגני ניקוד ויצירת טבלאות OpenType.", "פתיחת העורך", () => OpenTool("glyph-editor.html", "עורך גליפים וגופנים"), Color.FromArgb(217,119,6)));

        var note = new Label {
            Text = "עורך הספר, העברת הניקוד ועורך הגופנים פועלים מאותה סביבת Windows. עורך הגופנים כולל עריכת קווי מתאר Bézier, עוגני ניקוד ויצירת טבלאות OpenType. נדרשת רשת להפעלת מנוע העיבוד.",
            Dock = DockStyle.Fill, ForeColor = Muted, Font = new Font("Segoe UI", 10),
            TextAlign = ContentAlignment.TopRight, Padding = new Padding(4, 20, 4, 0)
        };
        home.Controls.Add(note);
    }

    private Panel MakeCard(string title, string body, string actionText, Action action, Color accent)
    {
        var card = new Panel { Width = 310, Height = 210, BackColor = Color.White, Margin = new Padding(0, 0, 16, 12), Padding = new Padding(18) };
        card.Paint += (_, e) => {
            using var pen = new Pen(Color.FromArgb(229, 233, 242));
            e.Graphics.DrawRectangle(pen, 0, 0, card.Width - 1, card.Height - 1);
            using var brush = new SolidBrush(accent);
            e.Graphics.FillRectangle(brush, 0, 0, card.Width, 5);
        };
        var t = new Label { Text = title, Dock = DockStyle.Top, Height = 42, Font = new Font("Segoe UI", 15, FontStyle.Bold), ForeColor = Ink, TextAlign = ContentAlignment.MiddleRight };
        var b = new Label { Text = body, Dock = DockStyle.Top, Height = 74, Font = new Font("Segoe UI", 9.5F), ForeColor = Muted, TextAlign = ContentAlignment.TopRight };
        var btn = new Button { Text = actionText + "  ←", Dock = DockStyle.Bottom, Height = 42, BackColor = accent, ForeColor = Color.White, FlatStyle = FlatStyle.Flat, Cursor = Cursors.Hand, Font = new Font("Segoe UI", 9.5F, FontStyle.Bold) };
        btn.FlatAppearance.BorderSize = 0;
        btn.Click += (_, _) => action();
        card.Controls.Add(btn); card.Controls.Add(b); card.Controls.Add(t);
        return card;
    }

    private async Task InitializeWebView()
    {
        try
        {
            await web.EnsureCoreWebView2Async();
            web.CoreWebView2.Settings.AreDefaultContextMenusEnabled = true;
            web.CoreWebView2.Settings.IsStatusBarEnabled = false;
            web.CoreWebView2.SetVirtualHostNameToFolderMapping("studio.local", assetsPath, CoreWebView2HostResourceAccessKind.Allow);
            webReady = true;
        }
        catch (Exception ex)
        {
            MessageBox.Show("לא ניתן להפעיל את רכיב התצוגה של Windows (WebView2).\n\nיש להתקין את Microsoft Edge WebView2 Runtime.\n\n" + ex.Message,
                "רכיב חסר", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }

    private void OpenTool(string file, string title)
    {
        pageTitle.Text = title;
        var path = Path.Combine(assetsPath, file);
        if (!File.Exists(path))
        {
            MessageBox.Show($"קובץ הכלי לא נמצא: {file}\nיש לוודא שחבילת התוכנה חולצה במלואה.", "קובץ חסר", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        if (!webReady)
        {
            MessageBox.Show("רכיב התצוגה עדיין אינו מוכן או שאינו מותקן.", "לא ניתן לפתוח", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        web.Visible = true;
        web.BringToFront();
        header.BringToFront();
        web.CoreWebView2.Navigate($"https://studio.local/{Uri.EscapeDataString(file)}");
    }


}