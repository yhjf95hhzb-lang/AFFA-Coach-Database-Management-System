// Choosing files a second time adds to the list instead of replacing it
document.querySelectorAll('input[type=file][multiple]').forEach(function (input) {
  if (typeof DataTransfer !== 'function') return;
  var bag = new DataTransfer();
  var list = document.createElement('div');
  list.className = 'filelist';
  input.insertAdjacentElement('afterend', list);
  function draw() {
    input.files = bag.files;
    list.textContent = '';
    Array.from(bag.files).forEach(function (file, index) {
      var chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'pill';
      chip.textContent = (index + 1) + '. ' + file.name + '  ✕';
      chip.onclick = function () { bag.items.remove(index); draw(); };
      list.appendChild(chip);
    });
    if (bag.files.length) {
      var hint = document.createElement('small');
      hint.textContent = 'Yenə fayl seçsəniz, siyahıya əlavə olunacaq.';
      list.appendChild(hint);
    }
  }
  input.addEventListener('change', function () {
    Array.from(input.files).forEach(function (file) {
      var same = Array.from(bag.files).some(function (old) {
        return old.name === file.name && old.size === file.size && old.lastModified === file.lastModified;
      });
      if (!same) bag.items.add(file);
    });
    draw();
  });
});
// Coming back with the back button must not leave buttons disabled
window.addEventListener('pageshow', function () {
  document.querySelectorAll('button:disabled').forEach(function (b) { b.disabled = false; });
});
document.querySelectorAll('[data-copy]').forEach(function (button) {
  button.addEventListener('click', function () {
    navigator.clipboard.writeText(document.getElementById(button.dataset.copy).value).then(function () {
      button.textContent = 'Kopyalandı ✓';
    });
  });
});

// Dashboard numbers count up once
if(!matchMedia('(prefers-reduced-motion: reduce)').matches){
  document.querySelectorAll('.stat strong').forEach(function(el){
    var end=parseInt(el.textContent,10), start=performance.now();
    if(!end) return;
    requestAnimationFrame(function step(now){
      var p=Math.min((now-start)/800,1); el.textContent=Math.round(end*p);
      if(p<1) requestAnimationFrame(step);
    });
  });
}
