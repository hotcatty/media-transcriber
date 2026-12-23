// Standalone WinForms rendering. Uses the same curves and 520x344 layout as Cocoa.
using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Windows.Forms;
using System.IO;
using System.Web.Script.Serialization;

public class SetupView : Form {
    public string Heading, Stage, Percent, Detail, Context, Support;
    public bool HelpOpen, Failed;
    public int Progress = -1;
    Image sky;
    object[][] cat;
    Font small = new Font("Microsoft YaHei UI", 14, FontStyle.Regular, GraphicsUnit.Pixel);
    Font normal = new Font("Microsoft YaHei UI", 16, FontStyle.Regular, GraphicsUnit.Pixel);
    Font title = new Font("Microsoft YaHei UI", 18, FontStyle.Bold, GraphicsUnit.Pixel);
    Brush gray = new SolidBrush(Color.FromArgb(102,102,102));

    public SetupView(string background, string curves) {
        DoubleBuffered = true;
        ClientSize = new Size(520,344);
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        ControlBox = false;
        MaximizeBox = false;
        BackColor = Color.Black;
        if (File.Exists(background)) sky = Image.FromFile(background);
        if (File.Exists(curves)) cat = new JavaScriptSerializer().Deserialize<object[][]>(File.ReadAllText(curves));
    }

    public static void Round(Graphics g, Brush brush, float x, float y, float w, float h, float r) {
        float d = Math.Min(r*2, Math.Min(w,h));
        if (d <= 0) return;
        using (var path = new GraphicsPath()) {
            path.AddArc(x, y, d, d, 180, 90);
            path.AddArc(x+w-d, y, d, d, 270, 90);
            path.AddArc(x+w-d, y+h-d, d, d, 0, 90);
            path.AddArc(x, y+h-d, d, d, 90, 90);
            path.CloseFigure();
            g.FillPath(brush,path);
        }
    }

    void Cat(Graphics g, bool paws) {
        if (cat == null) return;
        foreach (object[] part in cat) {
            string color = (string)part[0];
            if ((color == "paw") != paws) continue;
            var points = new PointF[(part.Length-2)/2];
            for (int i=0; i<points.Length; ++i)
                points[i] = new PointF(Convert.ToSingle(part[2+2*i]), Convert.ToSingle(part[3+2*i]));
            using (var path = new GraphicsPath()) {
                path.AddBeziers(points);
                int stroke = Convert.ToInt32(part[1]);
                if (stroke > 0) using (var pen = new Pen(Color.White,stroke*2)) g.DrawPath(pen,path);
                g.FillPath(color == "white" ? Brushes.White : Brushes.Black,path);
            }
        }
    }

    void Label(Graphics g, string text, Font font, Brush color, int x, int y, int w, int h, StringAlignment align) {
        using (var format = new StringFormat()) {
            format.Alignment = align;
            g.DrawString(text ?? "",font,color,new RectangleF(x,y,w,h),format);
        }
    }

    protected override void OnPaint(PaintEventArgs e) {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
        g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        if (sky != null) g.DrawImage(sky,0,-65,520,520);
        Cat(g,false);
        Round(g,Brushes.White,24,112,472,188,20);
        Cat(g,true);
        Label(g,Heading,title,Brushes.Black,42,142,436,34,StringAlignment.Center);
        if (!Failed) {
            Label(g,Stage,normal,Brushes.Black,50,190,338,28,StringAlignment.Near);
            Label(g,Percent,normal,Brushes.Black,388,190,82,28,StringAlignment.Far);
            using (var track = new SolidBrush(Color.FromArgb(235,235,235))) Round(g,track,52,226,416,8,4);
            float x = Progress < 0 ? (float)(135*(1-Math.Cos(Environment.TickCount*0.005236))) : 0;
            Round(g,Brushes.Black,52+x,226,Progress < 0 ? 146 : (416*Progress/100f),8,4);
        }
        Label(g,Detail,small,gray,46,Failed ? 180 : 248,428,48,StringAlignment.Center);
        if (HelpOpen) {
            using (var mask = new SolidBrush(Color.FromArgb(128,0,0,0))) g.FillRectangle(mask,ClientRectangle);
            Round(g,Brushes.White,48,46,424,252,20);
            Label(g,"遇到问题？",title,Brushes.Black,70,66,350,32,StringAlignment.Near);
            Label(g,Context,small,gray,70,105,380,80,StringAlignment.Near);
            Label(g,Support,small,Brushes.Black,70,186,380,42,StringAlignment.Near);
        }
    }
}

public class SetupButton : Button {
    public bool Primary;
    public SetupButton() {
        FlatStyle = FlatStyle.Flat;
        FlatAppearance.BorderSize = 0;
        BackColor = Color.White;
        Cursor = Cursors.Hand;
        Font = new Font("Microsoft YaHei UI",16,FontStyle.Regular,GraphicsUnit.Pixel);
    }
    protected override void OnPaint(PaintEventArgs e) {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        bool help = Text == "?";
        g.Clear(help ? Color.Black : Color.White);
        if (help) {
            using (var pen = new Pen(Color.White,1.6f)) g.DrawEllipse(pen,7,7,22,22);
        } else if (Text != "×") {
            bool over = ClientRectangle.Contains(PointToClient(Cursor.Position));
            int c = Primary ? (over ? 42 : 0) : (over ? 226 : 242);
            using (var b = new SolidBrush(Color.FromArgb(c,c,c)))
                SetupView.Round(g,b,0,0,Width,Height,12);
        }
        TextRenderer.DrawText(g,Text,Font,ClientRectangle,Primary || help ? Color.White : Color.Black,
            TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
        if (Focused && ShowFocusCues) ControlPaint.DrawFocusRectangle(g,Rectangle.Inflate(ClientRectangle,-5,-5));
    }
}
