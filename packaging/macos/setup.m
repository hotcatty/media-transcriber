// Native setup UI must remain usable even without Python, a WebView or a server.
#import <Cocoa/Cocoa.h>
#import <signal.h>
#import <unistd.h>

// The two native windows share the site's artwork and the black cat's curves.
static void fill(NSRect rect, CGFloat radius, NSColor *color) {
    [color setFill];
    [[NSBezierPath bezierPathWithRoundedRect:rect xRadius:radius yRadius:radius] fill];
}

@interface Sky : NSView
@property(strong) NSImage *sky;
@property(strong) NSArray *cat;
@property CGFloat progress;
@property BOOL failed;
@end

@implementation Sky
- (BOOL)isFlipped { return YES; }
- (void)drawRect:(NSRect)dirty {
    [NSColor.blackColor setFill]; NSRectFill(self.bounds);
    [_sky drawInRect:NSMakeRect(0,-65,520,520) fromRect:NSZeroRect
           operation:NSCompositingOperationSourceOver fraction:1 respectFlipped:YES hints:nil];
    for (NSArray *part in _cat) {
        if ([part[0] isEqual:@"paw"]) continue;
        [self drawPart:part];
    }
    fill(NSMakeRect(24,112,472,188),20,NSColor.whiteColor);
    for (NSArray *part in _cat) if ([part[0] isEqual:@"paw"]) [self drawPart:part];
    if (!_failed) {
        fill(NSMakeRect(52,226,416,8),4,[NSColor colorWithWhite:0.92 alpha:1]);
        CGFloat width = _progress < 0 ? 0.35 : _progress / 100.;
        CGFloat x = _progress < 0 ? 0.325 * (1 - cos(NSProcessInfo.processInfo.systemUptime*5.236)) : 0;
        if (width > 0) fill(NSMakeRect(52+416*x,226,416*width,8),4,NSColor.blackColor);
    }
}
- (void)drawPart:(NSArray *)p {
    NSBezierPath *path = [NSBezierPath bezierPath];
    [path moveToPoint:NSMakePoint([p[2] doubleValue],[p[3] doubleValue])];
    for (NSUInteger i=4; i+5<p.count; i+=6) {
        [path curveToPoint:NSMakePoint([p[i+4] doubleValue],[p[i+5] doubleValue])
             controlPoint1:NSMakePoint([p[i] doubleValue],[p[i+1] doubleValue])
             controlPoint2:NSMakePoint([p[i+2] doubleValue],[p[i+3] doubleValue])];
    }
    if ([p[1] doubleValue]) {
        [NSColor.whiteColor setStroke]; path.lineWidth = 2*[p[1] doubleValue]; [path stroke];
    }
    [([p[0] isEqual:@"white"] ? NSColor.whiteColor : NSColor.blackColor) setFill];
    [path fill];
}
@end

@interface HelpSheet : NSView
@end
@implementation HelpSheet
- (BOOL)isFlipped { return YES; }
- (void)drawRect:(NSRect)rect {
    fill(self.bounds,0,[NSColor colorWithWhite:0 alpha:0.5]);
    fill(NSMakeRect(48,46,424,252),20,NSColor.whiteColor);
}
@end

@interface SetupButton : NSButton
@property BOOL primary, symbol;
@end
@implementation SetupButton
- (void)drawRect:(NSRect)rect {
    BOOL help = [self.title isEqual:@"?"];
    NSColor *ink = self.primary || help ? NSColor.whiteColor : NSColor.blackColor;
    if (!self.enabled) ink = [ink colorWithAlphaComponent:0.5];
    if (help) {
        [ink setStroke];
        NSBezierPath *ring = [NSBezierPath bezierPathWithOvalInRect:NSInsetRect(self.bounds,7,7)];
        ring.lineWidth = 1.6; [ring stroke];
    } else if (!self.symbol) {
        CGFloat white = self.primary ? (self.highlighted ? 0.16 : 0) : (self.highlighted ? 0.88 : 0.95);
        fill(self.bounds,12,[NSColor colorWithWhite:white alpha:1]);
    }
    NSFont *font = [NSFont systemFontOfSize:help ? 14 : self.symbol ? 22 : 16
                                    weight:help ? NSFontWeightSemibold : NSFontWeightRegular];
    NSDictionary *attributes = @{NSFontAttributeName:font, NSForegroundColorAttributeName:ink};
    NSSize size = [self.title sizeWithAttributes:attributes];
    [self.title drawAtPoint:NSMakePoint((self.bounds.size.width-size.width)/2,
                            (self.bounds.size.height-size.height)/2) withAttributes:attributes];
}
@end


@interface Setup : NSObject
@property(strong) NSWindow *panel;
@property(strong) NSTextField *step, *heading, *detail, *support;
@property(strong) Sky *sky;
@property(strong) NSView *container, *sheet;
@property(strong) SetupButton *help, *reportButton;
@property(strong) NSTextField *percent, *context;
@property(strong) NSButton *retry, *closeButton;
@property(copy) NSString *report, *status, *diagnostics;
@property(strong) NSDate *started;
@property pid_t owner;
@end

@implementation Setup
- (NSTextField *)label:(NSRect)rect size:(int)size {
    NSTextField *label = [NSTextField wrappingLabelWithString:@""];
    label.frame = rect;
    label.font = [NSFont systemFontOfSize:size];
    label.textColor = [NSColor colorWithWhite:0.4 alpha:1];
    [_container addSubview:label];
    return label;
}

- (SetupButton *)action:(NSString *)title at:(NSRect)frame target:(SEL)action primary:(BOOL)primary {
    SetupButton *item = [[SetupButton alloc] initWithFrame:frame];
    item.title = title;
    item.action = action;
    item.target = self;
    item.bordered = NO;
    item.primary = primary;
    [_container addSubview:item];
    return item;
}

- (void)copyReport:(id)sender {
    NSPasteboard *board = NSPasteboard.generalPasteboard;
    [board clearContents];
    _support.stringValue = [board setString:_report forType:NSPasteboardTypeString]
        ? @"诊断已复制，可以粘贴到微信发给 edecev2009" : @"无法复制，请保存诊断后发到微信 edecev2009";
}

- (void)saveReport:(id)sender {
    NSSavePanel *dialog = [NSSavePanel savePanel];
    dialog.nameFieldStringValue = @"猫听转文字-安装诊断.txt";
    NSString *snapshot = _report;
    [dialog beginSheetModalForWindow:_panel completionHandler:^(NSModalResponse result) {
        if (result != NSModalResponseOK) return;
        self.support.stringValue = [snapshot writeToURL:dialog.URL atomically:YES encoding:NSUTF8StringEncoding error:NULL]
            ? @"诊断已保存，可以把文件发到微信 edecev2009" : @"保存失败，请换个位置或复制诊断";
    }];
}

- (void)restart:(id)sender {
    NSTask *task = [NSTask new];
    NSString *dir = NSProcessInfo.processInfo.arguments.firstObject.stringByDeletingLastPathComponent;
    task.executableURL = [NSURL fileURLWithPath:[dir stringByAppendingPathComponent:@"launcher"]];
    if ([task launchAndReturnError:NULL]) [NSApp terminate:nil];
    else _support.stringValue = @"请重新打开解压后的猫听转文字";
}

- (void)toggleHelp:(id)sender {
    _sheet.hidden = !_sheet.hidden;
    _help.hidden = !_sheet.hidden;
    _retry.hidden = _closeButton.hidden = !_sky.failed || !_sheet.hidden;
    _retry.keyEquivalent = _sheet.hidden ? @"\r" : @"";
    _reportButton.keyEquivalent = _sheet.hidden ? @"" : @"\r";
    if (!_sheet.hidden) {
        _support.stringValue = @"把诊断发到微信 edecev2009，我来帮你看看。";
        [_panel makeFirstResponder:_reportButton];
    } else {
        [_panel makeFirstResponder:_help];
    }
}

- (void)refresh:(NSTimer *)timer {
    NSData *bytes = [NSData dataWithContentsOfFile:_status];
    NSDictionary *info = bytes ? [NSJSONSerialization JSONObjectWithData:bytes options:0 error:NULL] : nil;
    BOOL exited = getppid() != _owner || kill(_owner, 0) != 0;
    if ([info[@"done"] boolValue]) { [NSApp terminate:nil]; return; }
    if (!info && !exited) return;
    NSString *error = info[@"error"];
    if (!error.length && exited) error = @"启动程序意外退出，请重试。";
    NSInteger seconds = (NSInteger)-_started.timeIntervalSinceNow;
    NSNumber *value = info[@"progress"];
    NSNumber *step = info[@"step"] ?: @1;
    NSString *title = info[@"title"] ?: @"正在打开猫听转文字";
    NSString *message = info[@"message"] ?: @"";
    NSString *progress = !value || value.integerValue < 0 ? @"" : [NSString stringWithFormat:@"%@%%",value];
    NSString *line = [NSString stringWithFormat:@"%@/6   %@", step, title];
    _sky.progress = value ? value.doubleValue : -1;
    _sky.failed = error.length > 0;
    _sky.needsDisplay = YES;
    _heading.stringValue = step.integerValue < 5 ? @"稍等一下，猫听正在准备" : @"马上就好，准备开工啦";
    _step.stringValue = line;
    _percent.stringValue = progress;
    _detail.stringValue = [message componentsSeparatedByString:@"\n"].firstObject;
    _context.stringValue = [NSString stringWithFormat:@"%@  %@   ·   已用 %ld 秒\n%@",line,progress,(long)seconds,
                            error.length ? error : message];
    #if defined(__arm64__)
    NSString *arch = @"arm64";
    #else
    NSString *arch = @"x86_64";
    #endif
    self.report = [@[ @"猫听转文字 · Mac 安装诊断 20261223c", NSDate.date.description,
        NSProcessInfo.processInfo.operatingSystemVersionString, arch,
        line, progress, [NSString stringWithFormat:@"已用 %ld 秒",(long)seconds], message,
        info[@"events"] ?: @"", error ?: @"" ] componentsJoinedByString:@"\n"];
    if (error.length) {
        _heading.stringValue = @"没装好，再试一次吧";
        _step.hidden = _percent.hidden = YES;
        _detail.frame = NSMakeRect(48,180,424,50);
        _detail.stringValue = step.integerValue == 3 ? @"下载中断了，重试会保留已经校验的组件。" : error;
        _retry.hidden = _closeButton.hidden = !_sheet.hidden;
        _retry.enabled = exited;
        if (exited) {
            [_report writeToFile:_diagnostics atomically:YES encoding:NSUTF8StringEncoding error:NULL];
            [timer invalidate];
        }
    }
}

- (void)show {
    _panel = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 520, 344)
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskFullSizeContentView
        backing:NSBackingStoreBuffered defer:NO];
    _panel.title = @"猫听转文字";
    _panel.titleVisibility = NSWindowTitleHidden;
    _panel.titlebarAppearsTransparent = YES;
    _panel.movableByWindowBackground = YES;
    _panel.releasedWhenClosed = NO;
    _panel.appearance = [NSAppearance appearanceNamed:NSAppearanceNameAqua];
    _sky = [[Sky alloc] initWithFrame:NSMakeRect(0,0,520,344)];
    NSString *resources = [NSProcessInfo.processInfo.arguments.firstObject.stringByDeletingLastPathComponent
                           stringByAppendingPathComponent:@"../Resources"];
    _sky.sky = [[NSImage alloc] initWithContentsOfFile:[resources stringByAppendingPathComponent:@"app/static/img/space-bg.jpg"]];
    NSData *shapes = [NSData dataWithContentsOfFile:[resources stringByAppendingPathComponent:@"cat.json"]];
    if (shapes) _sky.cat = [NSJSONSerialization JSONObjectWithData:shapes options:0 error:NULL];
    _panel.contentView = _sky;
    _container = _sky;
    _heading = [self label:NSMakeRect(45,144,430,32) size:18];
    _heading.alignment = NSTextAlignmentCenter;
    _heading.font = [NSFont systemFontOfSize:18 weight:NSFontWeightMedium];
    _heading.textColor = NSColor.blackColor;
    _step = [self label:NSMakeRect(52,192,336,24) size:16];
    _step.textColor = NSColor.blackColor;
    _percent = [self label:NSMakeRect(388,192,80,24) size:16];
    _percent.textColor = NSColor.blackColor;
    _percent.alignment = NSTextAlignmentRight;
    _detail = [self label:NSMakeRect(42,249,436,40) size:14];
    _detail.alignment = NSTextAlignmentCenter;
    _help = [self action:@"?" at:NSMakeRect(466,22,36,36) target:@selector(toggleHelp:) primary:NO];
    _help.symbol = YES;
    [_help setAccessibilityLabel:@"遇到问题"];
    _closeButton = [self action:@"关闭" at:NSMakeRect(120,232,132,44) target:@selector(terminate:) primary:NO];
    _closeButton.target = NSApp;
    _retry = [self action:@"重试" at:NSMakeRect(268,232,132,44) target:@selector(restart:) primary:YES];
    _retry.keyEquivalent = @"\r";
    _retry.hidden = _closeButton.hidden = YES;
    _sheet = [[HelpSheet alloc] initWithFrame:_sky.bounds];
    [_sky addSubview:_sheet];
    _sheet.hidden = YES;
    _container = _sheet;
    NSTextField *caption = [self label:NSMakeRect(72,69,300,24) size:16];
    caption.stringValue = @"遇到问题？";
    caption.font = [NSFont systemFontOfSize:16 weight:NSFontWeightSemibold];
    caption.textColor = NSColor.blackColor;
    SetupButton *dismiss = [self action:@"×" at:NSMakeRect(419,59,36,36) target:@selector(toggleHelp:) primary:NO];
    dismiss.symbol = YES;
    dismiss.keyEquivalent = @"\e";
    [dismiss setAccessibilityLabel:@"关闭帮助"];
    _context = [self label:NSMakeRect(72,109,376,75) size:14];
    _support = [self label:NSMakeRect(72,187,376,42) size:15];
    _support.textColor = NSColor.blackColor;
    [self action:@"保存诊断" at:NSMakeRect(72,230,182,44) target:@selector(saveReport:) primary:NO];
    _reportButton = [self action:@"复制诊断" at:NSMakeRect(266,230,182,44) target:@selector(copyReport:) primary:YES];
    _started = NSDate.date;
    [self refresh:[NSTimer scheduledTimerWithTimeInterval:0.25 target:self selector:@selector(refresh:)
                                                userInfo:nil repeats:YES]];
    [NSTimer scheduledTimerWithTimeInterval:1./30 repeats:YES block:^(NSTimer *timer) {
        if (self.sky.failed) { [timer invalidate]; return; }
        if (self.sky.progress < 0 && self.sheet.hidden) [self.sky setNeedsDisplayInRect:NSMakeRect(52,226,416,8)];
    }];
    [_panel center];
    [_panel makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}
@end

int main(int argc, const char **argv) {
    @autoreleasepool {
        if (argc != 3) return 2;
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        __attribute__((objc_precise_lifetime)) Setup *setup = [Setup new];
        setup.owner = getppid();
        setup.status = [NSString stringWithUTF8String:argv[1]];
        setup.diagnostics = [NSString stringWithUTF8String:argv[2]];
        if ([setup.status isEqualToString:@"--busy"]) {
            NSAlert *busy = [NSAlert new];
            busy.messageText = @"猫听转文字正在启动";
            busy.informativeText = @"请查看已打开的窗口。如果旧版一直停在准备页面，请退出旧版后再打开新下载的应用。";
            [busy addButtonWithTitle:@"好"];
            [NSApp activateIgnoringOtherApps:YES];
            [busy runModal];
            return 0;
        }
        [setup show];
        [NSApp run];
    }
    return 0;
}
